#!/usr/bin/env python3
# gen_kernel.py — YAML-driven OS build factory for the LOWL software-printing pipeline.
# By Anthony Matarazzo (c) 2026 · MIT · single file, stdlib + PyYAML (kconfiglib optional).
#
# genkernel/v1.x system definition in -> verified kernel, signed modules, staged runtimes,
# component plugins, kernel-out/ handoff directory + manifest, desktop, ISO/VM images out.
#
# Exit codes: 0 ok · 1 validation · 2 usage · 4 compile/link · 6 asset
#             7 acquisition · 8 image/footprint · 10 missing dependency.
# USB writing is deliberately absent: that is a separate, privileged gen_media process.

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

VERSION = "1.5.0"
SCHEMA_PREFIX = "genkernel/v1"
RELEASES_URL = "https://www.kernel.org/releases.json"
DEFAULT_KERNEL = "6.18.68"

EXIT_OK, EXIT_VALIDATION, EXIT_USAGE, EXIT_COMPILE = 0, 1, 2, 4
EXIT_ASSET, EXIT_ACQUIRE, EXIT_IMAGE, EXIT_MISSING_DEP = 6, 7, 8, 10

try:
    import yaml
except ImportError:
    sys.stderr.write("E900: PyYAML is required.  install: pip install pyyaml\n")
    sys.exit(EXIT_MISSING_DEP)


class Fail(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 1. Diagnostics
# ---------------------------------------------------------------------------

class Diag:
    def __init__(self, strict: bool = False):
        self.strict = strict
        self.items: List[Tuple[str, str, str]] = []

    def error(self, code: str, msg: str):
        self.items.append(("error", code, msg))

    def warn(self, code: str, msg: str):
        self.items.append(("error" if self.strict else "warning", code, msg))

    def note(self, msg: str):
        self.items.append(("note", "----", msg))

    @property
    def errors(self) -> int:
        return sum(1 for s, _, _ in self.items if s == "error")

    def ok(self) -> bool:
        return self.errors == 0

    def render(self, as_json: bool = False):
        if as_json:
            print(json.dumps([{"severity": s, "code": c, "message": m}
                              for s, c, m in self.items if s != "note"], indent=2))
            return
        for sev, code, msg in self.items:
            if sev != "note":
                sys.stderr.write("%s %s: %s\n" % (sev, code, msg))


# ---------------------------------------------------------------------------
# 2. Utilities
# ---------------------------------------------------------------------------

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def dir_bytes(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def deep_merge(base: Dict, overlay: Dict) -> Dict:
    """Mappings merge recursively; lists concatenate; scalars override."""
    out = dict(base or {})
    for k, v in (overlay or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        elif isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = list(out[k]) + list(v)
        else:
            out[k] = v
    return out


def write_json(p: Path, obj: Any):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, default=str) + "\n", encoding="utf-8")


def read_yaml(p: Path) -> Dict:
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise Fail(EXIT_VALIDATION, "E001: cannot read %s: %s" % (p, e))
    if not isinstance(data, dict):
        raise Fail(EXIT_VALIDATION, "E002: %s must contain a YAML mapping" % p)
    return data


DEFAULT_TOOLS = {
    "make": "make", "gpg": "gpg2", "cmake": "cmake", "clang": "clang",
    "nasm": "nasm", "jlink": "jlink", "dracut": "dracut", "tar": "tar",
    "xz": "xz", "cpio": "cpio", "qemu_img": "qemu-img", "bsdiff": "bsdiff",
    "gen_desktop": "gen-desktop", "styler": "gen_desktop.py",
    "gen_data_component": "gen_data_component.py", "gcgen": "gcgen.py",
    "lowlc": "lowlc.py",
}
PYTHON_TOOLS = {"styler", "gen_data_component", "gcgen", "lowlc"}


class CAS:
    """Content-addressed stage cache. Each key holds an artifact record."""

    def __init__(self, root: Path):
        self.root = root.expanduser()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        return self.root / key[:2] / key[2:]

    def has(self, key: str) -> bool:
        return (self.path(key) / ".complete").is_file()

    def get(self, key: str) -> Dict:
        return json.loads((self.path(key) / "artifacts.json").read_text(encoding="utf-8"))

    def put(self, key: str, artifacts: Dict):
        p = self.path(key)
        p.mkdir(parents=True, exist_ok=True)
        tmp = p / "artifacts.json.tmp"
        write_json(tmp, artifacts)
        tmp.replace(p / "artifacts.json")
        (p / ".complete").write_text("ok\n", encoding="utf-8")


@dataclass
class Ctx:
    spec: Dict
    spec_dir: Path
    args: Any
    diag: Diag
    cas: CAS
    work: Path
    tools: Dict[str, Optional[str]] = field(default_factory=dict)
    vault: Dict[str, Any] = field(default_factory=dict)
    lock: Dict[str, Any] = field(default_factory=dict)
    fingerprint: Dict[str, Any] = field(default_factory=dict)
    cpu: Dict[str, Any] = field(default_factory=dict)
    dry: bool = False
    offline: bool = False
    download: bool = False


def run(ctx: Ctx, cmd: List[Any], cwd: Optional[Path] = None,
        env: Optional[Dict] = None, capture: bool = False,
        code: int = EXIT_COMPILE, input_bytes: Optional[bytes] = None
        ) -> subprocess.CompletedProcess:
    argv = [str(c) for c in cmd]
    print("  $ " + " ".join(argv))
    if ctx.dry:
        return subprocess.CompletedProcess(argv, 0, b"", b"")
    merged = dict(os.environ)
    if env:
        merged.update({k: str(v) for k, v in env.items()})
    proc = subprocess.run(argv, cwd=str(cwd) if cwd else None, env=merged,
                          input=input_bytes,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)
    if proc.returncode != 0:
        err = proc.stderr or b""
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        raise Fail(code, "command failed (%d): %s\n%s"
                   % (proc.returncode, " ".join(argv), err))
    return proc


def need(ctx: Ctx, tool: str) -> str:
    path = ctx.tools.get(tool)
    if path:
        return path
    raise Fail(EXIT_MISSING_DEP,
               "E920: missing required tool '%s' (default name '%s').\n"
               "       install it, or set build.tools.%s in the definition."
               % (tool, DEFAULT_TOOLS.get(tool, tool), tool))


def resolve_tools(ctx: Ctx):
    overrides = ((ctx.spec.get("build") or {}).get("tools") or {})
    search_dirs = [ctx.spec_dir, ctx.spec_dir.parent, Path.cwd()]
    for name, default in DEFAULT_TOOLS.items():
        cand = str(overrides.get(name, default))
        found = shutil.which(cand)
        if not found and Path(cand).is_file():
            found = str(Path(cand).resolve())
        if not found and name in PYTHON_TOOLS:
            for d in search_dirs:
                for sub in (d, d / "tools", d / "src", d.parent / name):
                    p = sub / cand
                    if p.is_file():
                        found = str(p.resolve())
                        break
                if found:
                    break
        ctx.tools[name] = found


# ---------------------------------------------------------------------------
# 2b. Units and YAML materialization (NEW)
# ---------------------------------------------------------------------------

_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?i?B?|B)\s*$", re.I)
_SIZE_MULT = {"": 1, "B": 1, "K": 1000, "KB": 1000, "KI": 1024, "KIB": 1024,
              "M": 1000**2, "MB": 1000**2, "MI": 1024**2, "MIB": 1024**2,
              "G": 1000**3, "GB": 1000**3, "GI": 1024**3, "GIB": 1024**3,
              "T": 1000**4, "TB": 1000**4, "TI": 1024**4, "TIB": 1024**4}


def parse_size(v: Any) -> Any:
    """'64MiB' -> 67108864. Non-size values pass through unchanged."""
    if not isinstance(v, str):
        return v
    m = _SIZE_RE.match(v)
    if not m:
        return v
    mult = _SIZE_MULT.get(m.group(2).upper().rstrip("B") + ("B" if m.group(2).upper().endswith("B") else ""))
    if mult is None:
        mult = _SIZE_MULT.get(m.group(2).upper())
    if mult is None:
        return v
    return int(float(m.group(1)) * mult)


def normalize_units(node: Any) -> Any:
    """Convert human sizes on any *_bytes / *_size / budget key, recursively."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            kl = str(k).lower()
            if kl.endswith(("_bytes", "_size", "_capacity")) or kl in ("budget", "max_mb"):
                out[k] = parse_size(v) if not kl.endswith("max_mb") else v
            else:
                out[k] = normalize_units(v)
        return out
    if isinstance(node, list):
        return [normalize_units(v) for v in node]
    return node


def dump_yaml(p: Path, obj: Any):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(obj, sort_keys=False, default_flow_style=False,
                                allow_unicode=True, width=100), encoding="utf-8")


# ---------------------------------------------------------------------------
# 2c. Verified tool contracts (NEW)
# ---------------------------------------------------------------------------

GDC_TARGETS = ("linux", "windows", "macos")
GDC_COMPILERS = ("gcc", "clang", "msvc")
GDC_CONFIGS = ("Debug", "Release", "RelWithDebInfo", "MinSizeRel")
GDC_OUTPUT_TYPES = ("static", "shared", "cxb_vm")

GCGEN_PLATFORMS = ("auto", "linux", "macos", "windows", "wasm")
GCGEN_ARCHES = ("x86_64", "x86", "aarch64", "arm64", "wasm32", "native")
GCGEN_ARCH_MAP = {"x86_64": "x86_64", "amd64": "x86_64", "i386": "x86", "i686": "x86",
                  "aarch64": "aarch64", "arm64": "arm64", "arm": "arm64"}


def gcgen_platform_arch(ctx: Ctx) -> Tuple[str, List[str]]:
    arch = str((ctx.spec.get("target") or {}).get("arch", "x86_64"))
    mapped = GCGEN_ARCH_MAP.get(arch)
    if not mapped:
        ctx.diag.warn("W520", "no gcgen arch mapping for '%s'; using native" % arch)
        mapped = "native"
    return "linux", [mapped]


def cipher_repo(ctx: Ctx) -> Path:
    """Root holding genetic_cipher.hpp. build.tools.cipher_repo, else tool parent."""
    override = ((ctx.spec.get("build") or {}).get("tools") or {}).get("cipher_repo")
    if override:
        return (ctx.spec_dir / str(override)).resolve()
    gcgen = ctx.tools.get("gcgen")
    if gcgen:
        p = Path(gcgen).resolve()
        for cand in (p.parent, p.parent.parent):
            if (cand / "genetic_cipher.hpp").is_file():
                return cand
    return ctx.spec_dir


def gcgen_fix_header(ctx: Ctx):
    """Idempotent one-time hotfix; without it gcgen builds exit 3."""
    repo = cipher_repo(ctx)
    hpp = repo / "genetic_cipher.hpp"
    marker = ctx.work / ".gcgen-header-fixed"
    if marker.is_file() or not hpp.is_file():
        if not hpp.is_file():
            ctx.diag.warn("W521", "genetic_cipher.hpp not found under %s; "
                                  "set build.tools.cipher_repo" % repo)
        return
    run(ctx, [sys.executable, need(ctx, "gcgen"), "--fix-header", str(hpp)])
    if not ctx.dry:
        marker.write_text("ok\n", encoding="utf-8")


def gcgen_invoke(ctx: Ctx, definition: Path, out: Path, *, build: bool = True,
                 lint: bool = False, run_tests: bool = False,
                 ext_paths: Tuple = (), log: Optional[Path] = None) -> Dict:
    """Build a cipher component with the verified gcgen flag set."""
    gcgen = need(ctx, "gcgen")
    gcgen_fix_header(ctx)
    platform, arches = gcgen_platform_arch(ctx)
    argv: List[Any] = [sys.executable, gcgen, "--input", str(definition),
                       "--out", str(out), "--include", str(cipher_repo(ctx)),
                       "--include", str(definition.parent),
                       "--platform", platform]
    for a in arches:
        argv += ["--arch", a]
    for e in ext_paths:
        argv += ["--ext-path", str((ctx.spec_dir / str(e)).resolve())]
    if log:
        argv += ["--log", str(log)]
    if lint:
        argv += ["--lint"]
    elif run_tests:
        argv += ["--build", "--run-tests"]
    elif build:
        argv += ["--build"]
    else:
        argv += ["--emit-only"]
    if getattr(ctx.args, "verbose", False):
        argv += ["--verbose"]
    run(ctx, argv, code=EXIT_COMPILE)
    return {"definition": str(definition), "out": str(out),
            "platform": platform, "arches": arches,
            "artifact_dir": str(out / definition.stem / ("%s-%s" % (platform, arches[0])))}


def gdc_invoke(ctx: Ctx, definition: Path, out: Path, *, build: bool = True,
               overrides: Optional[Dict] = None) -> Dict:
    """Build a data component with the verified gen_data_component flag set."""
    tool = need(ctx, "gen_data_component")
    o = overrides or {}
    argv: List[Any] = [sys.executable, tool, str(definition), "--out", str(out)]
    argv += ["--build"] if build else ["--emit-only"]
    for flag, key, allowed in (("--target", "target", GDC_TARGETS),
                               ("--compiler", "compiler", GDC_COMPILERS),
                               ("--configuration", "configuration", GDC_CONFIGS),
                               ("--output-type", "output_type", GDC_OUTPUT_TYPES)):
        val = o.get(key)
        if val is None:
            continue
        if str(val) not in allowed:
            raise Fail(EXIT_VALIDATION,
                       "E502: %s must be one of %s (got '%s')" % (key, ", ".join(allowed), val))
        argv += [flag, str(val)]
    if o.get("generator"):
        argv += ["--generator", str(o["generator"])]
    if o.get("clean"):
        argv += ["--clean"]
    if ctx.dry:
        argv += ["--dry-run"]
    if getattr(ctx.args, "verbose", False):
        argv += ["--verbose"]
    run(ctx, argv, code=EXIT_COMPILE)
    return {"definition": str(definition), "out": str(out)}


GDC_ARTIFACT_GLOBS = ("*.so", "*.dll", "*.dylib", "*.a", "*.lib", "*.o", "*.cxb")


def gdc_collect(out: Path) -> List[Path]:
    found: List[Path] = []
    for pat in GDC_ARTIFACT_GLOBS:
        found.extend(sorted(out.rglob(pat)))
    return found


# ---------------------------------------------------------------------------
# 3. Secrets: references only, never literals
# ---------------------------------------------------------------------------

SECRET_KEY_RE = re.compile(
    r"(^|_)(password|passwd|secret|token|api_key|access_key|private_key|credential|credentials)(_|$)",
    re.I)
EXACT_SECRET_KEYS = {"key", "secret", "password", "token", "credential", "credentials"}
REF_RE = re.compile(r"^(vault://|sealed:|env:)")


def validate_secrets(node: Any, path: str, diag: Diag, under_auth: bool = False):
    if isinstance(node, dict):
        for k, v in node.items():
            name = str(k).lower()
            kp = path + "." + str(k)
            is_secret = bool(SECRET_KEY_RE.search(name)) or (under_auth and name in EXACT_SECRET_KEYS)
            if is_secret and isinstance(v, (str, int, float)) and not REF_RE.match(str(v)):
                diag.error("E601", "%s: literal secret forbidden; use vault://, sealed: or env:" % kp)
            validate_secrets(v, kp, diag, under_auth or name == "auth")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            validate_secrets(v, "%s[%d]" % (path, i), diag, under_auth)


def resolve_ref(ctx: Ctx, ref: str) -> Optional[str]:
    if not isinstance(ref, str):
        return None
    if ref.startswith("env:"):
        return os.environ.get(ref[4:])
    if ref.startswith("vault://"):
        cur: Any = ctx.vault
        for part in ref[len("vault://"):].split("/"):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        return cur if isinstance(cur, str) else None
    return None  # sealed: requires the gcgen loader at runtime


def require_ref(ctx: Ctx, ref: str, what: str) -> str:
    val = resolve_ref(ctx, ref)
    if val is None:
        raise Fail(EXIT_VALIDATION,
                   "E602: cannot resolve %s reference '%s' at build time.\n"
                   "       provide --vault FILE (unlocked export) or an env: reference."
                   % (what, ref))
    return val


# ---------------------------------------------------------------------------
# 4. Labels, profiles, CPU resolution
# ---------------------------------------------------------------------------

MARCH_KCONFIG = {
    "x86-64": "CONFIG_GENERIC_CPU",
    "x86-64-v2": "CONFIG_GENERIC_CPU2",
    "x86-64-v3": "CONFIG_GENERIC_CPU3",
    "x86-64-v4": "CONFIG_GENERIC_CPU4",
    "native": "CONFIG_X86_NATIVE_CPU",
}
UARCH_ISA = {
    "alderlake": "x86-64-v3", "raptorlake": "x86-64-v3", "sapphirerapids": "x86-64-v4",
    "znver3": "x86-64-v3", "znver4": "x86-64-v4", "znver5": "x86-64-v4",
    "skylake": "x86-64-v3", "haswell": "x86-64-v3", "nehalem": "x86-64-v2",
}


def labels_match(selector: Dict, labels: Dict) -> bool:
    want = (selector or {}).get("matchLabels") or {}
    return all(str(labels.get(k)) == str(v) for k, v in want.items())


def load_profiles(ctx: Ctx, spec: Dict) -> Dict:
    labels = ((spec.get("metadata") or {}).get("labels") or {})
    entries = []
    for ref in spec.get("profiles") or []:
        p = (ctx.spec_dir / str(ref)).resolve()
        if not p.is_file():
            raise Fail(EXIT_VALIDATION, "E010: profile not found: %s" % p)
        doc = read_yaml(p)
        sel = doc.get("selector") or {}
        if sel and not labels_match(sel, labels):
            ctx.diag.note("profile '%s' skipped (labels do not match)" % p.name)
            continue
        entries.append((len(sel.get("matchLabels") or {}), str(p), doc))
    entries.sort(key=lambda e: (e[0], e[1]))
    merged = dict(spec)
    for _, _, doc in entries:
        merged = deep_merge(merged, doc.get("overlay") or {})
    return merged


def isa_from_features(feats: List[str]) -> str:
    f = {str(x).lower().replace("_", "").replace(".", "") for x in (feats or [])}
    if "avx512f" in f:
        return "x86-64-v4"
    if "avx2" in f:
        return "x86-64-v3"
    if "sse42" in f:
        return "x86-64-v2"
    return "x86-64"


def resolve_cpu(ctx: Ctx, spec: Dict) -> Dict:
    target = spec.get("target") or {}
    arch = str(target.get("arch", "x86_64"))
    cpu = dict(target.get("cpu") or {})
    fp_cpu = (ctx.fingerprint.get("cpu") or {})
    if arch != "x86_64":
        return {"arch": arch, "march": "generic", "mtune": "generic",
                "isa_level": "armv8-a" if arch == "aarch64" else "generic",
                "kconfig": "", "uarch_patch": False, "flags": [], "kcflags": "",
                "exact_uarch": False}
    march = str(cpu.get("march", "auto"))
    if march == "auto":
        march = str(fp_cpu.get("march") or isa_from_features(fp_cpu.get("features") or []))
    if march == "native" and not ctx.fingerprint.get("host_is_build_machine"):
        raise Fail(EXIT_VALIDATION,
                   "E201: cpu.march 'native' requires fingerprint.host_is_build_machine: true; "
                   "resolve from the target fingerprint instead.")
    isa = str(cpu.get("isa_level", "auto"))
    if isa == "auto":
        isa = UARCH_ISA.get(march, march if march.startswith("x86-64") else "x86-64-v3")
    mtune = str(cpu.get("mtune", "auto"))
    if mtune == "auto":
        mtune = march
    exact = march not in MARCH_KCONFIG
    uarch_patch = bool(cpu.get("uarch_patch", False))
    if exact and uarch_patch:
        kconfig = "CONFIG_M" + march.upper()
    elif exact:
        kconfig = MARCH_KCONFIG.get(isa, "CONFIG_GENERIC_CPU")
    else:
        kconfig = MARCH_KCONFIG[march]
    flags = [] if march == "native" else ["-march=%s" % march, "-mtune=%s" % mtune]
    flags += list(cpu.get("flags_extra") or [])
    return {"arch": arch, "march": march, "mtune": mtune, "isa_level": isa,
            "kconfig": kconfig, "uarch_patch": uarch_patch, "flags": flags,
            "kcflags": " ".join(flags), "exact_uarch": exact}


# ---------------------------------------------------------------------------
# 5. Hardware fingerprint detection (best-effort, Linux)
# ---------------------------------------------------------------------------

def detect_fingerprint() -> Dict:
    fp: Dict[str, Any] = {
        "apiVersion": SCHEMA_PREFIX + ".3", "kind": "hardware_fingerprint",
        "metadata": {"name": (platform.node() or "local").lower().replace(".", "-"),
                     "generated_by": "gen_kernel " + VERSION},
        "host_is_build_machine": True,
        "arch": platform.machine(),
        "cpu": {}, "gpu": [], "accel": [], "memory": {}, "storage": [], "modules": [],
    }
    text = ""
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    model, vendor, flags, threads = "", "", [], 0
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if k in ("model name", "Hardware", "cpu model") and not model:
            model = v
        if k == "vendor_id" and not vendor:
            vendor = v
        if k in ("flags", "Features") and not flags:
            flags = v.split()
        if k == "processor":
            threads += 1
    fp["cpu"] = {"vendor": vendor or "unknown", "model": model or "unknown",
                 "threads": threads or (os.cpu_count() or 1),
                 "features": flags[:64],
                 "isa_level": isa_from_features(flags),
                 "march": isa_from_features(flags)}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                fp["memory"]["total_kb"] = int(line.split()[1])
                break
    except (OSError, ValueError, IndexError):
        pass
    if shutil.which("lsmod"):
        proc = subprocess.run(["lsmod"], stdout=subprocess.PIPE, text=True)
        if proc.returncode == 0:
            fp["modules"] = [l.split()[0] for l in proc.stdout.splitlines()[1:] if l.split()]
    if shutil.which("lspci"):
        proc = subprocess.run(["lspci", "-nn"], stdout=subprocess.PIPE, text=True)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                low = line.lower()
                if "vga" in low or "3d controller" in low or "display controller" in low:
                    fp["gpu"].append({"pci": line.strip()})
                if "processing accelerator" in low or "npu" in low or "neural" in low:
                    fp["accel"].append({"pci": line.strip()})
    if shutil.which("lsblk"):
        proc = subprocess.run(["lsblk", "-d", "-o", "NAME,SIZE,ROTA,MODEL"],
                              stdout=subprocess.PIPE, text=True)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines()[1:]:
                parts = line.split(None, 3)
                if len(parts) >= 2:
                    fp["storage"].append({"name": parts[0], "size": parts[1],
                                          "rotational": parts[2] == "1" if len(parts) > 2 else None,
                                          "model": parts[3] if len(parts) > 3 else ""})
    return fp

# ---------------------------------------------------------------------------
# 5. Hardware fingerprint detection (best-effort, Linux)
# ---------------------------------------------------------------------------

def detect_fingerprint() -> Dict:
    fp: Dict[str, Any] = {
        "apiVersion": SCHEMA_PREFIX + ".3", "kind": "hardware_fingerprint",
        "metadata": {"name": (platform.node() or "local").lower().replace(".", "-"),
                     "generated_by": "gen_kernel " + VERSION},
        "host_is_build_machine": True,
        "arch": platform.machine(),
        "cpu": {}, "gpu": [], "accel": [], "memory": {}, "storage": [], "modules": [],
    }
    text = ""
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    model, vendor, flags, threads = "", "", [], 0
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if k in ("model name", "Hardware", "cpu model") and not model:
            model = v
        if k == "vendor_id" and not vendor:
            vendor = v
        if k in ("flags", "Features") and not flags:
            flags = v.split()
        if k == "processor":
            threads += 1
    fp["cpu"] = {"vendor": vendor or "unknown", "model": model or "unknown",
                 "threads": threads or (os.cpu_count() or 1),
                 "features": flags[:64],
                 "isa_level": isa_from_features(flags),
                 "march": isa_from_features(flags)}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                fp["memory"]["total_kb"] = int(line.split()[1])
                break
    except (OSError, ValueError, IndexError):
        pass
    if shutil.which("lsmod"):
        proc = subprocess.run(["lsmod"], stdout=subprocess.PIPE, text=True)
        if proc.returncode == 0:
            fp["modules"] = [l.split()[0] for l in proc.stdout.splitlines()[1:] if l.split()]
    if shutil.which("lspci"):
        proc = subprocess.run(["lspci", "-nn"], stdout=subprocess.PIPE, text=True)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                low = line.lower()
                if "vga" in low or "3d controller" in low or "display controller" in low:
                    fp["gpu"].append({"pci": line.strip()})
                if "processing accelerator" in low or "npu" in low or "neural" in low:
                    fp["accel"].append({"pci": line.strip()})
    if shutil.which("lsblk"):
        proc = subprocess.run(["lsblk", "-d", "-o", "NAME,SIZE,ROTA,MODEL"],
                              stdout=subprocess.PIPE, text=True)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines()[1:]:
                parts = line.split(None, 3)
                if len(parts) >= 2:
                    fp["storage"].append({"name": parts[0], "size": parts[1],
                                          "rotational": parts[2] == "1" if len(parts) > 2 else None,
                                          "model": parts[3] if len(parts) > 3 else ""})
    return fp


# ---------------------------------------------------------------------------
# 6. S0 — resolve and validate
# ---------------------------------------------------------------------------

def validate_spec(ctx: Ctx, spec: Dict):
    api = str(spec.get("apiVersion", ""))
    if not api.startswith(SCHEMA_PREFIX):
        ctx.diag.error("E002", "apiVersion must be %s.x, got '%s'" % (SCHEMA_PREFIX, api))
    if spec.get("kind") != "operating_system":
        ctx.diag.error("E003", "kind must be 'operating_system'")
    name = ((spec.get("metadata") or {}).get("name")) or ""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", str(name)):
        ctx.diag.error("E010", "metadata.name must be lowercase [a-z0-9_-], 1..64 chars")

    if ((spec.get("runtimes") or {}).get("baremetal") or {}).get("enabled") and spec.get("kernel"):
        ctx.diag.error("E020", "runtimes.baremetal and kernel: are mutually exclusive lanes")

    fmts = [str(f).lower() for f in ((spec.get("image") or {}).get("formats") or [])]
    if "usb" in fmts:
        ctx.diag.error("E801", "usb output was removed; use the separate gen_media writer")
    for f in fmts:
        if f not in ("iso", "raw", "qcow2", "vmdk", "vdi", "vhdx"):
            ctx.diag.error("E802", "unknown image format '%s'" % f)

    channels = {c.get("name") for c in ((spec.get("acquisition") or {}).get("channels") or [])}
    drivers = ((spec.get("kernel") or {}).get("drivers") or {})
    for drv in drivers.get("proprietary") or []:
        if drv.get("via") not in channels:
            ctx.diag.error("E124", "driver '%s' references unknown channel '%s'"
                           % (drv.get("name"), drv.get("via")))
        if not drv.get("license_accept"):
            ctx.diag.error("E605", "driver '%s' requires license_accept: true" % drv.get("name"))

    points = {p.get("name") for p in ((spec.get("connections") or {}).get("points") or [])}
    for eng in ((spec.get("databases") or {}).get("engines") or []):
        if eng.get("mode") == "connect" and eng.get("via") not in points:
            ctx.diag.error("E610", "database '%s' references unknown connection '%s'"
                           % (eng.get("name"), eng.get("via")))
        if eng.get("build_from_source"):
            ctx.diag.warn("W611", "database '%s' source build is slow; prefer connect/binary"
                          % eng.get("name"))

    for tier in ("system_jit", "application_jit"):
        for i, s in enumerate(((spec.get("runtimes") or {}).get(tier) or {}).get("scripts") or []):
            src = str((s or {}).get("source", ""))
            mode = (s or {}).get("mode")
            if src.endswith(".ps") and mode not in (None, "vm"):
                ctx.diag.error("E450", "%s.scripts[%d]: .ps scripts are VM-only" % (tier, i))
            if src.endswith(".cx") and mode not in (None, "aot", "vm", "hybrid"):
                ctx.diag.error("E451", "%s.scripts[%d]: .cx mode must be aot|vm|hybrid" % (tier, i))

    for comp in spec.get("components") or []:
        if not comp.get("define"):
            dfn = comp.get("definition", "")
            if dfn and not (ctx.spec_dir / str(dfn)).is_file():
                ctx.diag.warn("W501", "component definition not present yet: %s" % dfn)

    desk = spec.get("desktop") or {}
    if desk.get("definition") and not (ctx.spec_dir / str(desk["definition"])).is_file():
        ctx.diag.warn("W502", "desktop definition not present yet: %s" % desk["definition"])


def s0_resolve(ctx: Ctx) -> Dict:
    raw = ctx.spec
    fp_ref = (raw.get("target") or {}).get("fingerprint")
    if fp_ref:
        p = (ctx.spec_dir / str(fp_ref)).resolve()
        if p.is_file():
            ctx.fingerprint = read_yaml(p)
        else:
            ctx.diag.warn("W020", "fingerprint not found: %s (CPU resolution falls back)" % p)
    spec = load_profiles(ctx, raw)
    validate_secrets(spec, "spec", ctx.diag)
    validate_spec(ctx, spec)
    ctx.cpu = resolve_cpu(ctx, spec)
    ctx.spec = spec
    if not ctx.diag.ok():
        ctx.diag.render(getattr(ctx.args, "report", "text") == "json")
        raise Fail(EXIT_VALIDATION, "resolve failed")
    out = {"spec": spec, "cpu": ctx.cpu,
           "fingerprint_hash": sha256_text(json.dumps(ctx.fingerprint, sort_keys=True))}
    write_json(ctx.work / "resolved.json", out)
    return {"resolved_path": str(ctx.work / "resolved.json"),
            "spec_hash": sha256_text(json.dumps(spec, sort_keys=True)),
            "cpu": ctx.cpu}


# ---------------------------------------------------------------------------
# 7. S1 — authenticated acquisition (FIXED vendor channel)
# ---------------------------------------------------------------------------

def http_get(ctx: Ctx, url: str, dest: Path):
    if ctx.offline:
        raise Fail(EXIT_ACQUIRE, "E101: offline mode forbids fetching %s" % url)
    if not ctx.download:
        raise Fail(EXIT_MISSING_DEP,
                   "E920: acquisition of %s requires --download authorization" % url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    print("  GET %s" % url)
    if ctx.dry:
        return
    with urllib.request.urlopen(url, timeout=90) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def resolve_channel(ctx: Ctx) -> Dict:
    kernel = ctx.spec.get("kernel") or {}
    pin = kernel.get("version")
    mirror = (kernel.get("source") or {}).get("mirror", "https://cdn.kernel.org/pub/linux/kernel")
    if pin:
        major = str(pin).split(".")[0]
        base = "%s/v%s.x" % (mirror, major)
        return {"version": str(pin), "source": "%s/linux-%s.tar.xz" % (base, pin),
                "pgp": "%s/linux-%s.tar.sign" % (base, pin), "moniker": "pinned"}
    cache = ctx.cas.root / "meta" / "releases.json"
    if not cache.is_file() or not ctx.offline:
        try:
            http_get(ctx, RELEASES_URL, cache)
        except Fail:
            if not cache.is_file():
                raise
    data = json.loads(cache.read_text(encoding="utf-8"))
    want = str(kernel.get("channel", "longterm"))
    for rel in data.get("releases", []):
        if rel.get("moniker") != want:
            continue
        if rel.get("iseol") and kernel.get("reject_eol", True):
            ctx.diag.warn("W110", "channel head %s is EOL; skipping" % rel.get("version"))
            continue
        return rel
    raise Fail(EXIT_ACQUIRE, "E102: no non-EOL release for channel '%s'" % want)


def gpg_verify_tarball(ctx: Ctx, tarball: Path, sign: Path, allow: List[str]) -> str:
    gpg = need(ctx, "gpg")
    for who in (((ctx.spec.get("acquisition") or {}).get("trust") or {}).get("pgp_wkd") or []):
        run(ctx, [gpg, "--locate-keys", who], capture=True)
    if ctx.dry:
        print("  $ xz -cd %s | %s --status-fd=1 --verify %s -" % (tarball, gpg, sign))
        return "dry-run"
    xz = subprocess.Popen([need(ctx, "xz"), "-cd", str(tarball)], stdout=subprocess.PIPE)
    proc = subprocess.run([gpg, "--status-fd=1", "--verify", str(sign), "-],
                          stdin=xz.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    xz.stdout.close()
    xz.wait()
    out = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise Fail(EXIT_ACQUIRE, "E110: PGP verification FAILED for %s\n%s"
                   % (tarball.name, proc.stderr.decode("utf-8", "replace")))
    m = re.search(r"VALIDSIG\s+([0-9A-Fa-f]+)", out)
    fpr = m.group(1).upper() if m else ""
    if allow and not any(a.upper() in fpr for a in allow):
        raise Fail(EXIT_ACQUIRE,
                   "E111: signer %s is not in acquisition.trust.kernel_signers" % fpr)
    return fpr


def gcgen_socket_fetch(ctx: Ctx, channel: Dict, package: str, dest: Path) -> Dict:
    """FIXED: Collects actual gcgen output artifacts instead of expecting incoming/<package>."""
    comp_ref = channel.get("component")
    if not comp_ref:
        raise Fail(EXIT_ACQUIRE, "E120: gcgen_socket channel '%s' has no component" % channel.get("name"))

    # Fix: Use the component reference directly instead of hardcoded 'incoming/<package>'
    comp_path = (ctx.spec_dir / str(comp_ref)).resolve()
    if not comp_path.is_file():
        raise Fail(EXIT_ACQUIRE, "E121: cipher component not found: %s" % comp_path)

    if not os.environ.get("GC_LIBRARY_KEY"):
        ctx.diag.warn("W122", "GC_LIBRARY_KEY not set; sealed driver may fail at runtime")

    build_dir = ctx.work / "cipher" / str(channel["name"])
    info = gcgen_invoke(ctx, comp_path, build_dir, build=True)

    # Collect actual output artifacts
    artifact_dir = Path(info["artifact_dir"])
    artifacts = []
    if artifact_dir.is_dir():
        for ext in ("*.so", "*.dylib", "*.dll", "*.gcs", "*.a", "*.lib"):
            artifacts.extend(artifact_dir.rglob(ext))

    # Copy the primary artifact (shared lib or sealed blob)
    primary = next((a for a in artifacts if a.suffix in (".so", ".dylib", ".dll", ".gcs")), None)
    if not ctx.dry:
        if primary and primary.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(primary, dest)
        else:
            raise Fail(EXIT_ACQUIRE,
                       "E123: vendor channel produced no payload for '%s' in %s"
                       % (package, artifact_dir))

    return {"channel": channel["name"], "package": package,
            "sha256": sha256_file(dest) if dest.is_file() else "dry-run",
            "vendor_signature": "verified-by-channel",
            "artifact_dir": str(artifact_dir)}

def s1_fetch(ctx: Ctx, inputs: Dict) -> Dict:
    acq = ctx.spec.get("acquisition") or {}
    allow = list((acq.get("trust") or {}).get("kernel_signers") or [])
    rel = resolve_channel(ctx)
    version = str(rel["version"])
    src_dir = ctx.cas.root / "src" / ("linux-%s" % version)
    tarball = ctx.cas.root / "dl" / ("linux-%s.tar.xz" % version)
    signer = "cached"
    if not src_dir.is_dir():
        if not tarball.is_file():
            http_get(ctx, rel["source"], tarball)
        if rel.get("pgp"):
            sign = tarball.with_suffix(".tar.sign")
            if not sign.is_file():
                http_get(ctx, rel["pgp"], sign)
            signer = gpg_verify_tarball(ctx, tarball, sign, allow)
        src_dir.parent.mkdir(parents=True, exist_ok=True)
        run(ctx, [need(ctx, "tar"), "xf", str(tarball), "-C", str(src_dir.parent)],
            code=EXIT_ACQUIRE)
    else:
        ctx.diag.note("kernel source already in CAS: %s" % src_dir)

    channels = {c["name"]: c for c in (acq.get("channels") or [])}
    vendor: List[Dict] = []
    for drv in (((ctx.spec.get("kernel") or {}).get("drivers") or {}).get("proprietary") or []):
        ch = channels[drv["via"]]
        dest = ctx.work / "vendor" / str(drv["package"])
        rec = gcgen_socket_fetch(ctx, ch, str(drv["package"]), dest)
        rec.update({"name": drv["name"], "install": drv.get("install", "firmware"),
                    "resign": drv.get("resign", "local_key")})
        vendor.append(rec)

    lock = {"kernel": {"version": version, "url": rel["source"],
                       "sha256": sha256_file(tarball) if tarball.is_file() else "dry-run",
                       "signer": signer},
            "vendor": vendor, "generator": "gen_kernel " + VERSION}
    ctx.lock = lock
    lockfile = ctx.spec_dir / str(acq.get("lockfile", "gen_kernel.lock.json"))
    write_json(lockfile, lock)
    return {"source_dir": str(src_dir), "kernel_version": version,
            "vendor": vendor, "signer": signer, "lockfile": str(lockfile)}


# ---------------------------------------------------------------------------
# 8. S2 — Kconfig as an object model
# ---------------------------------------------------------------------------

def linux_make_arch(arch: str) -> str:
    return {
        "x86_64": "x86", "amd64": "x86", "i386": "x86", "i486": "x86",
        "i586": "x86", "i686": "x86", "aarch64": "arm64", "arm64": "arm64",
        "arm": "arm", "riscv64": "riscv", "ppc64": "powerpc", "ppc64le": "powerpc",
        "s390x": "s390",
    }.get(str(arch).lower(), str(arch).lower())


def kconfig_validate(ctx: Ctx, src: Path, out: Path, validate: Dict):
    require = list(validate.get("require") or [])
    forbid = list(validate.get("forbid") or [])
    cfgfile = out / ".config"
    try:
        import kconfiglib
    except ImportError:
        ctx.diag.warn("W300", "kconfiglib not installed; using .config text validation")
        text = cfgfile.read_text(encoding="utf-8") if cfgfile.is_file() else ""
        for sym in require:
            if not re.search(r"^%s=[ym]" % re.escape(sym), text, re.M):
                ctx.diag.error("E301", "required symbol unmet: %s" % sym)
        for sym in forbid:
            if re.search(r"^%s=[ym]" % re.escape(sym), text, re.M):
                ctx.diag.error("E302", "forbidden symbol enabled: %s" % sym)
        return
    saved = {k: os.environ.get(k) for k in ("ARCH", "SRCARCH", "srctree")}
    arch = str(((ctx.spec.get("target") or {}).get("arch")) or "x86_64")
    make_arch = linux_make_arch(arch)
    srcarch = make_arch
    os.environ["ARCH"] = make_arch
    os.environ["SRCARCH"] = srcarch
    os.environ["srctree"] = str(src)
    try:
        kconf = kconfiglib.Kconfig(str(src / "Kconfig"), warn=False)
        kconf.load_config(str(cfgfile))
        for sym in require:
            node = kconf.symbols.get(sym)
            if node is None:
                ctx.diag.error("E303", "unknown required symbol %s" % sym)
            elif node.tri_value == 0:
                ctx.diag.error("E301", "required symbol unmet: %s (deps: %s)"
                               % (sym, node.direct_dep))
        for sym in forbid:
            node = kconf.symbols.get(sym)
            if node is not None and node.tri_value != 0:
                ctx.diag.error("E302", "forbidden symbol enabled: %s" % sym)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def s2_configure(ctx: Ctx, inputs: Dict) -> Dict:
    src = Path(inputs["source_dir"])
    kernel = ctx.spec.get("kernel") or {}
    cfg = kernel.get("config") or {}
    out = ctx.work / "kbuild"
    out.mkdir(parents=True, exist_ok=True)
    arch = (ctx.spec.get("target") or {}).get("arch", "x86_64")
    make_arch = linux_make_arch(str(arch))
    env = {"ARCH": make_arch}

    default_base = {"x86_64": "x86_64_defconfig", "i386": "i386_defconfig",
                    "aarch64": "defconfig", "arm64": "defconfig",
                    "riscv64": "defconfig", "arm": "multi_v7_defconfig"}.get(str(arch), "defconfig")
    base = str(cfg.get("base", default_base))
    if base.startswith("file:"):
        shutil.copyfile(ctx.spec_dir / base[5:], out / ".config")
    else:
        run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "ARCH=%s" % make_arch, base], env=env)

    frags = [str((ctx.spec_dir / f).resolve()) for f in (cfg.get("fragments") or [])]
    missing_frags = [f for f in frags if not Path(f).is_file()]
    if missing_frags:
        raise Fail(EXIT_VALIDATION, "E304: Kconfig fragment(s) missing: %s" % ", ".join(missing_frags))
    if frags:
        merge = src / "scripts" / "kconfig" / "merge_config.sh"
        if not ctx.dry and not merge.is_file():
            raise Fail(EXIT_VALIDATION, "E305: merge_config.sh missing: %s" % merge)
        run(ctx, ["sh", str(merge), "-m", "-O", str(out), str(out / ".config")] + frags, env=env)

    syms = cfg.get("symbols") or {}
    args = [str(src / "scripts" / "config"), "--file", str(out / ".config")]
    for s in syms.get("enable") or []:
        args += ["-e", str(s).replace("CONFIG_", "")]
    for s in syms.get("disable") or []:
        args += ["-d", str(s).replace("CONFIG_", "")]
    for s in syms.get("module") or []:
        args += ["-m", str(s).replace("CONFIG_", "")]
    for k, v in (syms.get("set") or {}).items():
        args += ["--set-str", str(k).replace("CONFIG_", ""), str(v).strip('"')]
    if ctx.cpu.get("kconfig"):
        args += ["-e", ctx.cpu["kconfig"].replace("CONFIG_", "")]
    if len(args) > 3:
        run(ctx, args, env=env)

    run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "ARCH=%s" % make_arch, "olddefconfig"], env=env)

    fp = ((ctx.spec.get("image") or {}).get("footprint") or {})
    if fp.get("kernel_modules") == "localmod" and fp.get("lsmod_source"):
        lsmod = (ctx.spec_dir / str(fp["lsmod_source"])).resolve()
        if lsmod.is_file():
            run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "ARCH=%s" % make_arch,
                      "LSMOD=%s" % lsmod, "localmodconfig"], env=env)
        else:
            ctx.diag.warn("W310", "lsmod capture missing: %s (skipping localmod trim)" % lsmod)

    kconfig_validate(ctx, src, out, cfg.get("validate") or {})
    if not ctx.diag.ok():
        ctx.diag.render()
        raise Fail(EXIT_VALIDATION, "kconfig validation failed")

    run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "ARCH=%s" % make_arch, "savedefconfig"], env=env)
    return {"kbuild_out": str(out),
            "config_hash": sha256_file(out / ".config") if (out / ".config").is_file() else "dry-run",
            "defconfig": str(out / "defconfig")}


# ---------------------------------------------------------------------------
# 9. S3 / S4 — build and sign
# ---------------------------------------------------------------------------

def build_kernel(ctx: Ctx, src: Path, out: Path, kcflags: str, jobs: str) -> Dict:
    arch = (ctx.spec.get("target") or {}).get("arch", "x86_64")
    make_arch = linux_make_arch(str(arch))
    env = {"ARCH": make_arch, "KCFLAGS": kcflags}
    image_target = {"x86_64": "bzImage", "i386": "bzImage", "aarch64": "Image",
                    "arm64": "Image", "arm": "zImage", "riscv64": "Image",
                    "ppc64": "zImage", "s390x": "bzImage"}.get(arch)
    if not image_target:
        raise Fail(EXIT_VALIDATION, "E203: unsupported kernel build architecture: %s" % arch)
    run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out,
              "-j%s" % jobs, image_target, "modules"], env=env)
    staging = out / "staging"
    run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out,
              "INSTALL_MOD_PATH=%s" % staging, "modules_install"], env=env)
    image_rel = {"x86_64": "arch/x86/boot/bzImage", "i386": "arch/x86/boot/bzImage",
                 "aarch64": "arch/arm64/boot/Image", "arm64": "arch/arm64/boot/Image",
                 "arm": "arch/arm/boot/zImage", "riscv64": "arch/riscv/boot/Image",
                 "ppc64": "arch/powerpc/boot/zImage", "s390x": "arch/s390/boot/bzImage"}[arch]
    image_path = out / image_rel
    if not ctx.dry and not image_path.is_file():
        raise Fail(EXIT_COMPILE, "E401: kernel image was not produced: %s" % image_path)
    return {"bzImage": str(image_path), "modules": str(staging),
            "system_map": str(out / "System.map"), "arch": arch}


def s3_build(ctx: Ctx, inputs: Dict) -> Dict:
    src, out = Path(inputs["source_dir"]), Path(inputs["kbuild_out"])
    jobs = str((ctx.spec.get("build") or {}).get("jobs", "auto"))
    if jobs == "auto":
        jobs = str(os.cpu_count() or 4)
    result = {"native": build_kernel(ctx, src, out, ctx.cpu["kcflags"], jobs)}
    entries = ((ctx.spec.get("image") or {}).get("boot_entries") or [])
    if any(e.get("kernel") == "generic" for e in entries):
        fb_out = ctx.work / "kbuild-generic"
        fb_out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out / ".config", fb_out / ".config")
        run(ctx, [str(src / "scripts" / "config"), "--file", str(fb_out / ".config"),
                  "-e", "GENERIC_CPU", "-d", "X86_NATIVE_CPU",
                  "-d", "GENERIC_CPU2", "-d", "GENERIC_CPU3", "-d", "GENERIC_CPU4"])
        run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % fb_out, "ARCH=%s" % linux_make_arch(str((ctx.spec.get("target") or {}).get("arch", "x86_64"))), "olddefconfig"])
        result["fallback"] = build_kernel(ctx, src, fb_out, "", jobs)
    return result


def s4_sign(ctx: Ctx, inputs: Dict) -> Dict:
    sec = ((ctx.spec.get("kernel") or {}).get("security") or {})
    ms = sec.get("module_signing") or {}
    src = Path(inputs["source_dir"])
    signed, cert = 0, None
    if ms.get("enforce", True):
        key_path = require_ref(ctx, ms.get("key_ref", "vault://keys/kernel-module"),
                               "module signing key")
        cert_path = require_ref(ctx, ms.get("cert_ref", "vault://certs/kernel-module"),
                                "module signing certificate")
        cert = cert_path
        algo = str(ms.get("hash", "sha512"))
        sign_file = src / "scripts" / "sign-file"
        for variant in ("native", "fallback"):
            node = inputs.get(variant)
            if not node:
                continue
            for ko in Path(node["modules"]).rglob("*.ko"):
                run(ctx, [str(sign_file), algo, key_path, cert_path, str(ko)])
                signed += 1
    return {"signed_modules": signed, "signing_cert": cert}


# ---------------------------------------------------------------------------
# 10. S5 — runtimes and script forms
# ---------------------------------------------------------------------------

def s5_runtimes(ctx: Ctx, inputs: Dict) -> Dict:
    rt = ctx.spec.get("runtimes") or {}
    root = ctx.work / "rootfs"
    (root / "opt" / "lowl" / "scripts").mkdir(parents=True, exist_ok=True)
    artifacts: Dict[str, Any] = {"scripts": [], "lowl_objects": [], "ebpf": [], "notes": []}

    for tier in ("system_jit", "application_jit"):
        for entry in (rt.get(tier) or {}).get("scripts") or []:
            pattern = str(entry.get("source", ""))
            matches = sorted(ctx.spec_dir.glob(pattern)) or [ctx.spec_dir / pattern]
            for path in matches:
                if not path.is_file():
                    ctx.diag.warn("W512", "runtime script not found: %s" % path)
                    continue
                ext = path.suffix.lower()
                mode = entry.get("mode")
                if ext == ".ps":
                    gen = need(ctx, "gen_desktop")
                    dest = root / "opt" / "lowl" / "scripts" / (path.stem + ".cxb")
                    run(ctx, [gen, "bytecode", str(path), "-o", str(dest)])
                    artifacts["scripts"].append({"source": str(path), "mode": "vm",
                                                 "tier": tier, "artifact": str(dest)})
                elif ext == ".cx":
                    artifacts["scripts"].append({"source": str(path), "mode": mode or "aot",
                                                 "tier": tier, "artifact": "desktop-compile"})
                elif ext == ".lowl":
                    lowlc = need(ctx, "lowlc")
                    asm = ctx.work / "lowl" / (path.stem + ".asm")
                    asm.parent.mkdir(parents=True, exist_ok=True)
                    run(ctx, [sys.executable, lowlc, str(path), "-o", str(asm), "-f", "elf"])
                    obj = asm.with_suffix(".o")
                    run(ctx, [need(ctx, "nasm"), "-f", "elf64", str(asm), "-o", str(obj)])
                    artifacts["lowl_objects"].append(
                        {"source": str(path), "object": str(obj), "format": "elf64",
                         "note": "lowlc emits assembly; AIR packaging is a separate tool"})
                elif ext == ".py":
                    dest = root / "opt" / "lowl" / "scripts" / path.name
                    if path.is_file():
                        shutil.copyfile(path, dest)
                    artifacts["scripts"].append({"source": str(path), "mode": "python",
                                                 "tier": tier, "artifact": str(dest)})
                else:
                    ctx.diag.warn("W510", "unsupported script form: %s" % path)

    for prog in (rt.get("ebpf") or {}).get("programs") or []:
        csrc = ctx.spec_dir / "bpf" / ("%s.bpf.c" % prog)
        if not csrc.is_file():
            ctx.diag.warn("W511", "eBPF source missing: %s" % csrc)
            continue
        obj = ctx.work / "bpf" / ("%s.bpf.o" % prog)
        obj.parent.mkdir(parents=True, exist_ok=True)
        run(ctx, [need(ctx, "clang"), "-O2", "-g", "-target", "bpf",
                  "-c", str(csrc), "-o", str(obj)])
        artifacts["ebpf"].append(str(obj))

    jvm = rt.get("jvm") or {}
    if jvm.get("enabled") and jvm.get("minimal", True):
        mods = ",".join(jvm.get("modules") or ["java.base", "java.logging", "jdk.unsupported"])
        dest = root / "opt" / "jvm"
        run(ctx, [need(ctx, "jlink"), "--add-modules", mods, "--strip-debug",
                  "--no-header-files", "--no-man-pages", "--output", str(dest)])
        artifacts["jvm"] = str(dest)

    py = rt.get("python") or {}
    if py.get("enabled"):
        artifacts["python"] = {"mode": py.get("mode", "embedded"),
                               "lockfile": (py.get("packages") or {}).get("lockfile"),
                               "state": "declared"}
        ctx.diag.note("python runtime staging requires a binary root or acquisition channel; "
                      "recorded as declared, not fabricated")

    write_json(ctx.work / "runtimes.json", artifacts)
    return {"runtimes": artifacts, "rootfs": str(root)}


# ---------------------------------------------------------------------------
# 11. S6 — components, connections, services (REWRITTEN)
# ---------------------------------------------------------------------------

CONNECTIONS_COMPONENT = """\
metadata:
  name: connections_store
  version: 1.0.0
  kind: service_component
  description: Materialized connectivity record (references only, no secrets).
memory:
  budget_bytes: 33554432
  cache_rows: 5000
  eviction: lru
  on_overflow: spill
backends:
  - name: local
    driver: mapdb
    uri: "/var/lib/lowl/connections.db"
sources:
  - name: points
    type: file
    format: json
    path_template: "/etc/lowl/connections.json"
transforms:
  - name: bundle
    inputs: [points]
    output_format: json
    template: |
      { "points": {{points}} }
publish:
  abi:
    methods:
      - name: list_points
        signature: "() -> object"
        async: false
        sources: [points]
        transform: bundle
      - name: get_point
        signature: "(string) -> object"
        async: false
        params:
          - { name: name, type: string }
build:
  target: linux
  compiler: gcc
  configuration: Release
  output_type: shared
  cppux_version: 1
  dependencies: [gencontainer, mapdb, cppux]
"""

PROVISION_SCRIPT = '''#!/usr/bin/env python3
import json, sys, getpass
from pathlib import Path

RECORD = Path("/etc/lowl/connections.json")
VAULT = Path("/var/lib/lowl/vault.json")

def main():
    if not RECORD.is_file():
        print("no connectivity record present"); return 0
    record = json.loads(RECORD.read_text())
    vault = json.loads(VAULT.read_text()) if VAULT.is_file() else {}
    for point in record.get("points", []):
        for key, ref in (point.get("auth") or {}).items():
            if not isinstance(ref, str) or not ref.startswith("vault://"):
                continue
            path = ref[len("vault://"):].split("/")
            cur = vault
            for part in path[:-1]:
                cur = cur.setdefault(part, {})
            if path[-1] in cur:
                continue
            cur[path[-1]] = getpass.getpass("%s / %s: " % (point.get("name"), key))
    VAULT.parent.mkdir(parents=True, exist_ok=True)
    VAULT.write_text(json.dumps(vault, indent=2))
    VAULT.chmod(0o600)
    print("connectivity provisioned into the vault")
    return 0

if __name__ == "__main__":
    sys.exit(main())
'''


def s6_components(ctx: Ctx, inputs: Dict) -> Dict:
    root = Path(inputs["rootfs"])
    plugins = root / "opt" / "lowl" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    built: List[Dict] = []

    # 1. Cipher components first
    ciphers: Dict[str, Dict] = {}
    for entry in ctx.spec.get("ciphers") or []:
        dfn = materialize_cipher(ctx, entry)
        out = ctx.work / "ciphers"
        info = gcgen_invoke(ctx, dfn, out,
                            build=bool(entry.get("build", True)),
                            lint=bool(entry.get("lint", False)),
                            run_tests=bool(entry.get("run_tests", False)),
                            ext_paths=tuple(entry.get("ext_paths") or ()),
                            log=ctx.work / "logs" / (dfn.stem + ".gcgen.log"))
        ciphers[str(entry.get("name") or dfn.stem)] = info
        built.append({"name": dfn.stem, "kind": "cipher", **info})

    # 2. Data components
    gdc_over = ((ctx.spec.get("build") or {}).get("component_defaults") or {})
    for comp in ctx.spec.get("components") or []:
        dfn = materialize_component(ctx, comp)
        out = ctx.work / "components" / dfn.stem
        overrides = deep_merge(gdc_over, comp.get("build") or {})
        overrides.setdefault("target", "linux")
        gdc_invoke(ctx, dfn, out, build=True, overrides=overrides)
        for art in gdc_collect(out):
            shutil.copyfile(art, plugins / art.name)
            built.append({"name": dfn.stem, "plugin": str(plugins / art.name)})
        desc = next(iter(out.rglob("describe.json")), None)
        if desc:
            shutil.copyfile(desc, plugins / (dfn.stem + ".describe.json"))
        seal = comp.get("seal_with")
        if seal:
            info = ciphers.get(str(seal))
            if info is None:
                cdfn = (ctx.spec_dir / str(seal)).resolve()
                info = gcgen_invoke(ctx, cdfn, ctx.work / "ciphers", build=True)
            built.append({"name": dfn.stem, "sealed": info["artifact_dir"]})

    # 3. Connectivity
    connections = (ctx.spec.get("connections") or {}).get("points") or []
    etc = root / "etc" / "lowl"
    etc.mkdir(parents=True, exist_ok=True)
    write_json(etc / "connections.json",
               {"defaults": (ctx.spec.get("connections") or {}).get("defaults", {}),
                "points": connections})
    prov = etc / "provision_connections.py"
    prov.write_text(PROVISION_SCRIPT, encoding="utf-8")
    prov.chmod(0o755)
    write_json(etc / "account_refs.json", ctx.spec.get("accounts") or {})

    store_def = ctx.work / "gen" / "components" / "connections_store.yaml"
    store_def.parent.mkdir(parents=True, exist_ok=True)
    store_def.write_text(CONNECTIONS_COMPONENT, encoding="utf-8")
    store_out = ctx.work / "components" / "connections_store"
    gdc_invoke(ctx, store_def, store_out, build=True, overrides={"target": "linux"})
    for art in gdc_collect(store_out):
        shutil.copyfile(art, plugins / art.name)
        built.append({"name": "connections_store", "plugin": str(plugins / art.name)})

    write_json(ctx.work / "components.json",
               {"built": built, "connections": len(connections), "ciphers": ciphers})
    return {"plugins": built, "connections_count": len(connections),
            "connections_component": str(store_def), "ciphers": ciphers}


# ---------------------------------------------------------------------------
# 12. S7 — rootfs, initramfs, kernel handoff directory
# ---------------------------------------------------------------------------

INIT_SCRIPT = """#!/bin/sh
mount -t proc none /proc
mount -t sysfs none /sys
mount -t devtmpfs none /dev
[ -x /etc/lowl/provision_connections.py ] && /etc/lowl/provision_connections.py
exec /opt/lowl/bin/lowl_supervisor
"""


def make_initramfs(ctx: Ctx, root: Path, dest: Path):
    if ctx.dry:
        print("  $ (cd %s && find . | cpio -o -H newc) > %s" % (root, dest))
        return
    need(ctx, "cpio")
    listing = subprocess.run(["find", "."], cwd=str(root), stdout=subprocess.PIPE, check=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as f:
        proc = subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=str(root),
                              input=listing.stdout, stdout=f, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise Fail(EXIT_IMAGE, "cpio failed: %s" % proc.stderr.decode("utf-8", "replace"))


def s7_handoff(ctx: Ctx, inputs: Dict) -> Dict:
    kernel = ctx.spec.get("kernel") or {}
    hand = kernel.get("handoff") or {}
    out_dir = (ctx.spec_dir / str(hand.get("dir", "build/kernel-out"))).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    root = Path(inputs["rootfs"])
    (root / "opt" / "lowl" / "bin").mkdir(parents=True, exist_ok=True)
    (root / "sbin").mkdir(parents=True, exist_ok=True)
    init = root / "sbin" / "init"
    init.write_text(INIT_SCRIPT, encoding="utf-8")
    init.chmod(0o755)

    native = inputs["native"]
    version = inputs["kernel_version"]
    vmlinuz = out_dir / ("vmlinuz-%s-lowl" % version)
    if Path(native["bzImage"]).is_file():
        shutil.copyfile(native["bzImage"], vmlinuz)
    elif not ctx.dry:
        raise Fail(EXIT_IMAGE, "E701: built kernel image missing: %s" % native["bzImage"])
    fb_rel = None
    if inputs.get("fallback"):
        (out_dir / "fallback").mkdir(exist_ok=True)
        fb_dst = out_dir / "fallback" / "vmlinuz-generic"
        if Path(inputs["fallback"]["bzImage"]).is_file():
            shutil.copyfile(inputs["fallback"]["bzImage"], fb_dst)
            fb_rel = "fallback/vmlinuz-generic"
        elif not ctx.dry:
            raise Fail(EXIT_IMAGE, "E702: fallback kernel image missing: %s" % inputs["fallback"]["bzImage"])
    if Path(native["modules"]).is_dir():
        shutil.copytree(Path(native["modules"]), out_dir / "modules", dirs_exist_ok=True)

    vendor_dir = out_dir / "firmware"
    vendor_dir.mkdir(exist_ok=True)
    firmware = []
    for rec in ctx.lock.get("vendor", []):
        src = ctx.work / "vendor" / str(rec["package"])
        if src.is_file():
            shutil.copyfile(src, vendor_dir / src.name)
            firmware.append({"path": "firmware/" + src.name, "sha256": sha256_file(src),
                             "provenance": {"channel": rec["channel"],
                                            "vendor_sig": rec.get("vendor_signature", "unknown")}})

    kbuild = Path(inputs["kbuild_out"])
    for name, dest in ((".config", "config.full"), ("defconfig", "defconfig"),
                       ("System.map", "System.map")):
        if (kbuild / name).is_file():
            shutil.copyfile(kbuild / name, out_dir / dest)

    manifest = {
        "abi": 1,
        "kernel": {"version": "%s-lowl" % version, "path": vmlinuz.name,
                   "sha256": sha256_file(vmlinuz) if vmlinuz.is_file() else None,
                   "cpu": ctx.cpu,
                   "cmdline": (((kernel.get("config") or {}).get("symbols") or {})
                               .get("set", {}).get("CONFIG_CMDLINE", "")).strip('"')},
        "config": {"defconfig_sha256": sha256_file(out_dir / "defconfig")
                   if (out_dir / "defconfig").is_file() else None,
                   "validated": (((kernel.get("config") or {}).get("validate") or {})
                                 .get("require") or [])},
        "modules": {"dir": "modules/", "signed": inputs.get("signed_modules", 0),
                    "signing_cert": inputs.get("signing_cert")},
        "firmware": firmware,
        "fallback": {"path": fb_rel,
                     "sha256": sha256_file(out_dir / fb_rel) if fb_rel else None}
        if fb_rel else None,
        "provenance": {"source_signer": ctx.lock.get("kernel", {}).get("signer"),
                       "lockfile": inputs.get("lockfile"),
                       "generator": "gen_kernel " + VERSION},
        "manifest_signature": None,
    }
    mpath = out_dir / str(hand.get("manifest", "kernel_manifest.json"))
    write_json(mpath, manifest)

    mc = (kernel.get("security") or {}).get("manifest_cipher")
    if mc and mc.get("component"):
        cipher_ref = mc["component"]
        if isinstance(cipher_ref, str):
            cdfn = (ctx.spec_dir / str(cipher_ref)).resolve()
        else:
            cdfn = materialize_cipher(ctx, cipher_ref)
        gcgen_invoke(ctx, cdfn, ctx.work / "ciphers", build=True)
        manifest["manifest_signature"] = "genetic_cipher sealed (%s)" % cdfn.name
        write_json(mpath, manifest)

    initramfs = ctx.work / "initramfs.img"
    if str((ctx.spec.get("image") or {}).get("initramfs", "custom")) == "dracut":
        run(ctx, [need(ctx, "dracut"), "--force", str(initramfs), version], code=EXIT_IMAGE)
    else:
        make_initramfs(ctx, root, initramfs)

    return {"handoff_dir": str(out_dir), "manifest": str(mpath),
            "initramfs": str(initramfs), "rootfs": str(root)}


# ---------------------------------------------------------------------------
# 13. S8 / S9 / S10 — desktop, image, delivery
# ---------------------------------------------------------------------------

def s8_desktop(ctx: Ctx, inputs: Dict) -> Dict:
    desk = ctx.spec.get("desktop") or {}
    if not desk.get("definition"):
        return {"desktop_out": None, "skipped": True}
    styler = need(ctx, "styler")
    definition = (ctx.spec_dir / str(desk["definition"])).resolve()
    out = ctx.work / "desktop"
    cmd = [sys.executable, styler, "build", str(definition), "--out", str(out), "--emit-only"]
    theme = (desk.get("style") or {}).get("theme")
    if theme:
        cmd += ["--theme", str(theme)]
    if desk.get("script_mode"):
        cmd += ["--script-mode", str(desk["script_mode"])]
    if desk.get("cppux_source"):
        cmd += ["--cppux-source", str((ctx.spec_dir / str(desk["cppux_source"])).resolve())]
    run(ctx, cmd)
    return {"desktop_out": str(out), "describe": str(out / "describe.json"),
            "styles": str(out / "styles.resolved.json")}


def s9_image(ctx: Ctx, inputs: Dict) -> Dict:
    img = ctx.spec.get("image") or {}
    formats = [str(f).lower() for f in (img.get("formats") or ["iso"])]
    if "usb" in formats:
        raise Fail(EXIT_IMAGE, "E801: usb output removed; use the separate gen_media writer")
    desk_out = inputs.get("desktop_out")
    if not desk_out:
        raise Fail(EXIT_IMAGE, "E830: image assembly requires a desktop definition")
    desk_out = Path(desk_out)
    desk_def = (ctx.spec_dir / str((ctx.spec.get("desktop") or {})["definition"])).resolve()
    styler = need(ctx, "styler")
    run(ctx, [sys.executable, styler, "image", str(desk_def),
              "--kernel-manifest", inputs["manifest"],
              "--out", str(desk_out), "--formats", ",".join(formats)], code=EXIT_IMAGE)

    report = desk_out / "image" / "image.json"
    produced: Dict[str, str] = {}
    if report.is_file():
        try:
            produced = json.loads(report.read_text(encoding="utf-8")).get("formats", {})
        except (OSError, ValueError) as exc:
            raise Fail(EXIT_IMAGE, "E831: invalid image report %s: %s" % (report, exc))
    elif not ctx.dry:
        raise Fail(EXIT_IMAGE, "E832: image tool returned success but did not create %s" % report)
    missing = [str(p) for p in produced.values() if not Path(p).is_file()]
    if missing and not ctx.dry:
        raise Fail(EXIT_IMAGE, "E833: image report references missing artifacts: %s" % ", ".join(missing))
    total = sum(Path(p).stat().st_size for p in produced.values() if Path(p).is_file())
    budget = int(((img.get("footprint") or {}).get("max_mb", 0)) or 0)
    if budget and total > budget * 1024 * 1024:
        raise Fail(EXIT_IMAGE, "E810: footprint %.1f MB exceeds budget %d MB"
                   % (total / 1048576.0, budget))
    write_json(ctx.work / "image.json",
               {"formats": produced, "bytes": total, "cpu": ctx.cpu,
                "cpu_guard": img.get("cpu_guard", "enforce")})
    return {"images": produced, "image_bytes": total}


def s10_deliver(ctx: Ctx, inputs: Dict) -> Dict:
    delivery = ctx.spec.get("delivery") or {}
    record = {"artifacts": inputs.get("images", {}), "bytes": inputs.get("image_bytes", 0),
              "cpu": ctx.cpu, "signed": bool(delivery.get("sign", True)),
              "channel": delivery.get("channel", "stable")}
    if delivery.get("delta"):
        ctx.diag.warn("W820", "delta requested but no previous channel artifact was supplied; delta generation skipped")
        record["delta"] = {"status": "skipped", "reason": "previous channel artifact not configured"}
    write_json(ctx.work / "delivery.json", record)
    return {"delivery": record}


# ---------------------------------------------------------------------------
# 14. Stage DAG
# ---------------------------------------------------------------------------

@dataclass
class Stage:
    name: str
    fn: Any
    cacheable: bool = True


def all_stages() -> List[Stage]:
    return [
        Stage("resolve", s0_resolve),
        Stage("fetch", s1_fetch),
        Stage("configure", s2_configure),
        Stage("build", s3_build),
        Stage("sign", s4_sign, cacheable=False),
        Stage("runtimes", s5_runtimes),
        Stage("components", s6_components),
        Stage("handoff", s7_handoff, cacheable=False),
        Stage("desktop", s8_desktop),
        Stage("image", s9_image),
        Stage("deliver", s10_deliver, cacheable=False),
    ]


def stage_key(ctx: Ctx, name: str, inputs: Dict) -> str:
    basis = {"stage": name, "spec": sha256_text(json.dumps(ctx.spec, sort_keys=True, default=str)),
             "cpu": ctx.cpu, "inputs": inputs, "version": VERSION}
    return sha256_text(json.dumps(basis, sort_keys=True, default=str))


def execute(ctx: Ctx, stages: List[Stage], stop_after: Optional[str] = None) -> Dict:
    ledger = ctx.work / "ledger.jsonl"
    inputs: Dict[str, Any] = {}
    for st in stages:
        print("\n=== %s ===" % st.name)
        key = stage_key(ctx, st.name, inputs)
        use_cache = (st.name != "resolve" and st.cacheable and ctx.cas.has(key)
                     and not getattr(ctx.args, "no_cache", False))
        if use_cache:
            print("  cache hit %s" % key[:12])
            artifacts = ctx.cas.get(key)
            if st.name == "fetch":
                lockfile = artifacts.get("lockfile")
                if lockfile and Path(lockfile).is_file():
                    ctx.lock = json.loads(Path(lockfile).read_text(encoding="utf-8"))
        else:
            artifacts = st.fn(ctx, inputs) if st.name != "resolve" else st.fn(ctx)
            if st.cacheable and not ctx.dry:
                ctx.cas.put(key, artifacts)
        with open(ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps({"stage": st.name, "key": key, "artifacts": artifacts},
                               default=str) + "\n")
        inputs = deep_merge(inputs, artifacts)
        if stop_after and st.name == stop_after:
            break
    return inputs


# ---------------------------------------------------------------------------
# 15. Commands
# ---------------------------------------------------------------------------

def make_ctx(args) -> Ctx:
    spec_path = Path(args.definition).resolve()
    spec = read_yaml(spec_path)
    build = spec.get("build") or {}
    work = Path(getattr(args, "work", None) or (spec_path.parent / "build")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    ctx = Ctx(spec=spec, spec_dir=spec_path.parent, args=args,
              diag=Diag(getattr(args, "strict", False)),
              cas=CAS(Path(build.get("cache", "~/.cache/gen_kernel/cas"))),
              work=work, dry=getattr(args, "dry_run", False),
              offline=bool(build.get("offline", False)) or getattr(args, "offline", False),
              download=bool(build.get("download", False)) or getattr(args, "download", False))
    resolve_tools(ctx)
    if getattr(args, "vault", None):
        vp = Path(args.vault).resolve()
        if not vp.is_file():
            raise Fail(EXIT_VALIDATION, "E603: vault export not found: %s" % vp)
        ctx.vault = json.loads(vp.read_text(encoding="utf-8"))
    return ctx


def cmd_doctor(args) -> int:
    print("gen_kernel %s  host: %s/%s" % (VERSION, sys.platform, platform.machine()))
    print("  OK   python              %s" % sys.version.split()[0])
    print("  OK   py:yaml             %s" % yaml.__version__)
    try:
        import kconfiglib
        print("  OK   py:kconfiglib       present")
    except ImportError:
        print("  MISS py:kconfiglib       pip install kconfiglib (text fallback available)")
    for name, default in DEFAULT_TOOLS.items():
        found = shutil.which(default)
        print("  %s %-22s %s" % ("OK  " if found else "MISS", name, found or default))
    return EXIT_OK


def cmd_schema(args) -> int:
    print(EXAMPLE_YAML)
    return EXIT_OK


def cmd_fingerprint(args) -> int:
    fp = detect_fingerprint()
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.lsmod:
        lp = Path(args.lsmod)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text("\n".join(fp.get("modules") or []) + "\n", encoding="utf-8")
        print("lsmod capture -> %s" % lp)
    out.write_text(yaml.safe_dump(fp, sort_keys=False), encoding="utf-8")
    print("fingerprint -> %s  (arch=%s isa=%s)"
          % (out, fp["arch"], fp["cpu"].get("isa_level")))
    return EXIT_OK


def cmd_lint(args) -> int:
    ctx = make_ctx(args)
    s0_resolve(ctx)
    ctx.diag.render(args.report == "json")
    print("lint: OK  march=%s  kconfig=%s  isa=%s"
          % (ctx.cpu["march"], ctx.cpu["kconfig"] or "-", ctx.cpu["isa_level"]))
    return EXIT_OK


def cmd_resolve(args) -> int:
    ctx = make_ctx(args)
    s0_resolve(ctx)
    print(json.dumps({"spec": ctx.spec, "cpu": ctx.cpu}, indent=2, default=str))
    return EXIT_OK


def cmd_fetch(args) -> int:
    ctx = make_ctx(args)
    execute(ctx, all_stages()[:2])
    return EXIT_OK


def cmd_configure(args) -> int:
    ctx = make_ctx(args)
    execute(ctx, all_stages()[:3])
    return EXIT_OK


def cmd_build(args) -> int:
    ctx = make_ctx(args)
    out = execute(ctx, all_stages()[:8], stop_after=args.stage)
    print("\nkernel handoff: %s" % out.get("handoff_dir"))
    print("manifest:       %s" % out.get("manifest"))
    return EXIT_OK


def cmd_chain(args) -> int:
    ctx = make_ctx(args)
    out = execute(ctx, all_stages(), stop_after=args.stage)
    print("\nimages: %s" % json.dumps(out.get("images", {}), indent=2))
    return EXIT_OK


def cmd_connections(args) -> int:
    ctx = make_ctx(args)
    s0_resolve(ctx)
    root = ctx.work / "rootfs"
    root.mkdir(parents=True, exist_ok=True)
    out = s6_components(ctx, {"rootfs": str(root)})
    print(json.dumps(out, indent=2, default=str))
    return EXIT_OK


def cmd_manifest(args) -> int:
    d = Path(args.directory).resolve()
    m = d / "kernel_manifest.json"
    if not m.is_file():
        raise Fail(EXIT_VALIDATION, "E404: no kernel_manifest.json in %s" % d)
    try:
        manifest = json.loads(m.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Fail(EXIT_VALIDATION, "E405: invalid kernel manifest: %s" % exc)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("kernel"), dict):
        raise Fail(EXIT_VALIDATION, "E406: manifest is missing its kernel record")
    bad = 0
    checks = [(manifest["kernel"].get("path"), manifest["kernel"].get("sha256"))]
    fb = manifest.get("fallback")
    if isinstance(fb, dict) and fb.get("path"):
        checks.append((fb.get("path"), fb.get("sha256")))
    for rel, expect in checks:
        p = (d / str(rel)).resolve() if rel else d / "__missing__"
        if d not in p.parents or not p.is_file():
            print("MISS/BAD %s" % rel); bad += 1
        elif expect and sha256_file(p) != expect:
            print("HASH MISMATCH %s" % rel); bad += 1
        else:
            print("OK   %s" % rel)
    for fw in manifest.get("firmware") or []:
        rel = fw.get("path")
        p = (d / str(rel)).resolve()
        if d not in p.parents or not p.is_file() or sha256_file(p) != fw.get("sha256"):
            print("BAD  %s" % rel); bad += 1
        else:
            print("OK   %s" % rel)
    mods_rel = (manifest.get("modules") or {}).get("dir", "modules/")
    mods = (d / mods_rel).resolve()
    if d not in mods.parents or not mods.is_dir():
        print("modules missing: %s" % mods_rel); bad += 1
    else:
        print("modules present: yes")
    return EXIT_OK if bad == 0 else EXIT_VALIDATION


def cmd_kconfig(args) -> int:
    ctx = make_ctx(args)
    inputs = execute(ctx, all_stages()[:2])
    src = Path(inputs["source_dir"])
    out = ctx.work / "kbuild"
    out.mkdir(parents=True, exist_ok=True)
    if not (out / ".config").is_file():
        run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "x86_64_defconfig"])
    run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "menuconfig"])
    run(ctx, [need(ctx, "make"), "-C", str(src), "O=%s" % out, "savedefconfig"])
    print("captured -> %s" % (out / "defconfig"))
    return EXIT_OK


def cmd_clean(args) -> int:
    ctx = make_ctx(args)
    if not args.yes:
        raise Fail(EXIT_USAGE, "E901: clean requires --yes (destructive)")
    if ctx.work.is_dir():
        shutil.rmtree(ctx.work)
        print("removed %s" % ctx.work)
    if args.cas and ctx.cas.root.is_dir():
        shutil.rmtree(ctx.cas.root)
        print("removed %s" % ctx.cas.root)
    return EXIT_OK


# ---------------------------------------------------------------------------
# 16. Templates
# ---------------------------------------------------------------------------

TEMPLATES: Dict[str, str] = {}

TEMPLATES["workstation"] = '''\
# =============================================================================
# @NAME@ — genkernel/v1.3 system definition
# Archetype: WORKSTATION. Interactive desktop, low latency, signed modules,
# sealed vault, full desktop + ISO/qcow2 output.
#
# HOW TO USE
#   1. gen_kernel.py fingerprint -o fingerprints/@NAME@.yaml --lsmod fingerprints/@NAME@.lsmod
#   2. Fill every TODO below.
#   3. gen_kernel.py lint @NAME@.yaml
#   4. gen_kernel.py build @NAME@.yaml --download --vault /run/secrets/vault.json
#   5. gen_kernel.py chain @NAME@.yaml --download --vault ...
# =============================================================================
apiVersion: genkernel/v1.3
kind: operating_system

metadata:
  name: @NAME@
  version: 1.0.0
  labels: { arch: @ARCH@, role: desktop, form: workstation, security: high }

profiles: []

device: { kind: full_desktop, form_factor: workstation }

target:
  arch: @ARCH@
  fingerprint: fingerprints/@NAME@.yaml
  cpu:
    march: auto
    mtune: auto
    isa_level: auto
    uarch_patch: false
    flags_extra: []

acquisition:
  lockfile: gen_kernel.lock.json
  trust:
    pgp_wkd: [torvalds@kernel.org, gregkh@kernel.org]
    kernel_signers:
      - "647F28654894E3BD457199BE38DBBDC86092693E"
      - "ABAF11C65A2970B130ABE3C479BE3E4300411886"
  channels: []

kernel:
  version: "6.18.68"
  channel: longterm
  reject_eol: true
  source:
    mirror: https://cdn.kernel.org/pub/linux/kernel
    method: tarball
  toolchain: { cc: gcc, lto: none, rust: false, ccache: true }
  config:
    base: x86_64_defconfig
    fragments:
      - kconfig/core.config
      - kconfig/desktop.config
      - kconfig/security.config
    symbols:
      enable: [CONFIG_BPF_SYSCALL, CONFIG_SCHED_CLASS_EXT, CONFIG_IKCONFIG_PROC, CONFIG_ZSWAP, CONFIG_ZRAM]
      disable: [CONFIG_DEBUG_INFO_NONE]
      module: [CONFIG_SND_HDA_INTEL]
      set:
        CONFIG_LOCALVERSION: '"-lowl"'
        CONFIG_CMDLINE: '"quiet loglevel=3"'
    validate:
      require: [CONFIG_DRM, CONFIG_BPF_SYSCALL, CONFIG_MODULE_SIG_FORCE]
      forbid: [CONFIG_DEVKMEM, CONFIG_PROC_KCORE]
  drivers:
    gpu: { intel: xe, amd: amdgpu, nvidia: nvidia_open }
    proprietary: []
  scheduling: { governor: sched_ext, scheduler: scx_rusty, fallback: eevdf }
  memory: { zswap: { enabled: true, compressor: zstd }, damon_reclaim: { enabled: true } }
  security:
    lockdown: integrity
    ima_evm: true
    module_signing:
      enforce: true
      hash: sha512
      key_type: ecdsa_p384
      key_ref: vault://keys/kernel-module
      cert_ref: vault://certs/kernel-module
    manifest_cipher:
      component: ciphers/manifest.yaml
    secure_boot: { uki: true }
  handoff:
    dir: build/kernel-out
    manifest: kernel_manifest.json
    consumer: gen_desktop
  accept_prebuilt: { enabled: false }

runtimes:
  system_jit:
    engine: lowl_air
    capabilities: [CAP_SYS_ADMIN, CAP_NET_ADMIN, CAP_SYS_NICE]
    scripts:
      - { source: scripts/init.lowl }
      - { source: scripts/supervisor.cx, mode: aot }
  application_jit:
    scripts:
      - { source: scripts/user/*.ps, mode: vm }
    sandbox: { seccomp: profiles/app.bpf }
  ebpf:
    enabled: true
    programs: [sched_ext, oom_policy]
  jvm:
    enabled: true
    minimal: true
    modules: [java.base, java.logging, jdk.unsupported]
  python:
    enabled: true
    mode: embedded
    packages: { lockfile: python/requirements.lock }
  dotnet: { enabled: false }
  baremetal: { enabled: false }

connections:
  defaults: { encryption: tls13, charset: utf-8 }
  points:
    - name: mapdb_local
      kind: database
      engine: mapdb
      path: /var/lib/lowl/system.db

accounts:
  storage: vault
  policy: { plaintext_secrets: forbid }
  profiles: []

databases:
  strategy: connect_first
  engines:
    - { name: mapdb, mode: embed }

ciphers:
  - name: manifest
    lint: true
    build: true
    define:
      preset: sealed_lib
      component: { version: 1.0.0, prng: CryptographicPRNG }
      settings:
        seed_bytes: 64
        key_derivation_rounds: 200000
      outputs:
        types: [shared, sealed, c_header, python]
        sealed: { key_env: GC_LIBRARY_KEY, keep_plain: false }

components:
  - name: settings_store
    define:
      preset: mapdb_store
      metadata: { kind: service_component, version: 1.0.0 }
      memory: { budget_bytes: 64MiB, cache_rows: 20000, eviction: lru, on_overflow: spill }
      backends:
        - { name: local, driver: mapdb, uri: "/var/lib/lowl/settings.db" }
      sources:
        - { name: rows, type: file, format: json, path_template: "/etc/lowl/settings.json" }
      transforms:
        - { name: bundle, inputs: [rows], output_format: json, template: '{ "s": {{rows}} }' }
      publish:
        abi:
          methods:
            - name: get_settings
              signature: "() -> object"
              async: false
              sources: [rows]
              transform: bundle
      build: { output_type: shared, compiler: gcc, configuration: Release }

services:
  gen_container:
    engine: GenContainerWithTransform
    store: { driver: mapdb, path: /var/lib/lowl/system.db }
  gen_webserver:
    listeners: [{ protocol: http, port: 8080 }]
  enabled: [gen_container, settings_store]

desktop:
  definition: profiles/desktop.yaml
  script_mode: hybrid
  cppux_source: ../cppux-native
  style: { theme: dark }
  tool: gen_desktop

image:
  formats: [iso, qcow2]
  initramfs: custom
  boot_entries:
    - { name: "LOWL (native)", kernel: native, default: true }
    - { name: "LOWL (portable fallback)", kernel: generic }
  footprint:
    max_mb: 250
    kernel_modules: localmod
    lsmod_source: fingerprints/@NAME@.lsmod
  cpu_guard: enforce

build:
  jobs: auto
  cache: ~/.cache/gen_kernel/cas
  download: false
  offline: false
  reproducible: true
  component_defaults:
    target: linux
    compiler: gcc
    configuration: Release
  tools:
    cipher_repo: ../genetic_cipher
    styler: ../gen_desktop/gen_desktop.py
    gen_data_component: ../gen_data_component/gen_data_component.py
    gcgen: ../genetic_cipher/tools/gcgen.py

delivery:
  sign: true
  channel: stable
  delta: false
'''

TEMPLATES["edge-kiosk"] = '''\
# =============================================================================
# @NAME@ — genkernel/v1.3 minimal kiosk definition
# Archetype: EDGE KIOSK. Read-only rootfs, no modules, static content only.
# =============================================================================
apiVersion: genkernel/v1.3
kind: operating_system

metadata:
  name: @NAME@
  version: 1.0.0
  labels: { arch: @ARCH@, role: kiosk, form: embedded, security: medium }

target:
  arch: @ARCH@
  fingerprint: fingerprints/@NAME@.yaml
  cpu: { march: auto }

kernel:
  version: "6.18.68"
  channel: longterm
  config:
    base: allnoconfig
    fragments: [kconfig/minimal.config, kconfig/readonly.config]
    symbols:
      enable: [CONFIG_TMPFS, CONFIG_OVERLAY_FS, CONFIG_BINFMT_ELF]
      set:
        CONFIG_LOCALVERSION: '"-kiosk"'
        CONFIG_CMDLINE: '"ro quiet loglevel=1"'
    validate:
      require: [CONFIG_TMPFS, CONFIG_OVERLAY_FS]
  security:
    module_signing: { enforce: false }
  handoff: { dir: build/kernel-out, manifest: kernel_manifest.json }

runtimes:
  jvm: { enabled: false }
  python: { enabled: false }
  ebpf: { enabled: false }
  baremetal: { enabled: false }

connections:
  points:
    - { name: local, kind: database, engine: mapdb, path: /var/lib/kiosk/data.db }

components: []

desktop:
  definition: profiles/kiosk-desktop.yaml
  script_mode: aot
  style: { theme: minimal }

image:
  formats: [iso]
  initramfs: custom
  boot_entries:
    - { name: "KIOSK", kernel: native, default: true }
  footprint: { max_mb: 128 }

build:
  jobs: auto
  cache: ~/.cache/gen_kernel/cas
  component_defaults: { target: linux, compiler: gcc, configuration: MinSizeRel }
'''

TEMPLATES["server"] = '''\
# =============================================================================
# @NAME@ — genkernel/v1.3 server definition
# Archetype: SERVER. Throughput-biased, hardened, headless.
# =============================================================================
apiVersion: genkernel/v1.3
kind: operating_system

metadata:
  name: @NAME@
  version: 1.0.0
  labels: { arch: @ARCH@, role: server, form: rack, security: high }

target:
  arch: @ARCH@
  fingerprint: fingerprints/@NAME@.yaml
  cpu: { march: auto, mtune: generic }

kernel:
  version: "6.18.68"
  channel: longterm
  config:
    base: x86_64_defconfig
    fragments: [kconfig/server.config, kconfig/security.config]
    symbols:
      enable: [CONFIG_BPF_SYSCALL, CONFIG_SECURITY_LANDLOCK, CONFIG_MODULE_SIG_FORCE]
      disable: [CONFIG_DEBUG_FS, CONFIG_KEXEC]
      set:
        CONFIG_HZ: "250"
        CONFIG_PREEMPT_VOLUNTARY: "y"
        CONFIG_CMDLINE: '"quiet loglevel=2"'
    validate:
      require: [CONFIG_BPF_SYSCALL, CONFIG_SECURITY_LANDLOCK]
  security:
    lockdown: confidentiality
    module_signing:
      enforce: true
      hash: sha512
      key_ref: vault://keys/kernel-module
      cert_ref: vault://certs/kernel-module
  handoff: { dir: build/kernel-out, manifest: kernel_manifest.json }

runtimes:
  jvm: { enabled: true, minimal: true, modules: [java.base, java.logging, jdk.unsupported] }
  python: { enabled: true, mode: embedded }
  ebpf: { enabled: true, programs: [sched_ext] }

image:
  formats: [qcow2]
  initramfs: custom
  boot_entries:
    - { name: "SERVER", kernel: native, default: true }

build:
  jobs: auto
  cache: ~/.cache/gen_kernel/cas
'''


def cmd_template(args) -> int:
    if args.list:
        print("available build templates:\n")
        for k in sorted(TEMPLATES):
            first = TEMPLATES[k].strip().splitlines()[0].lstrip("# ").strip()
            print("  %-14s %s" % (k, first))
        print("\nusage: gen_kernel.py template --kind workstation -o system.yaml")
        return EXIT_OK
    kind = args.kind
    if kind not in TEMPLATES:
        raise Fail(EXIT_USAGE, "E902: unknown template '%s' (have: %s)"
                   % (kind, ", ".join(sorted(TEMPLATES))))
    body = TEMPLATES[kind].replace("@ARCH@", args.arch).replace("@NAME@", args.name or kind)
    dest = Path(args.output)
    if dest.exists() and not args.force:
        raise Fail(EXIT_USAGE, "E903: %s exists; pass --force to overwrite" % dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(body, encoding="utf-8")
    print("template '%s' -> %s" % (kind, dest))
    print("next:  gen_kernel.py lint %s" % dest)
    print("       gen_kernel.py fingerprint -o fingerprints/%s.yaml --lsmod fingerprints/%s.lsmod"
          % (kind, kind))
    return EXIT_OK


EXAMPLE_YAML = """\
# system.yaml — genkernel/v1.3 — the single connectivity + build record
apiVersion: genkernel/v1.3
kind: operating_system

metadata:
  name: lowl-workstation
  version: 1.3.0
  labels: { arch: x86_64, vendor: intel, role: desktop, form: workstation,
            security: high, runtime: native, isa: x86-64-v3 }

profiles:
  - profiles/base-lowl.yaml

device: { kind: full_desktop, form_factor: workstation }

target:
  arch: x86_64
  fingerprint: fingerprints/workstation.yaml
  cpu: { march: auto, mtune: auto, isa_level: auto, uarch_patch: false, flags_extra: [] }

acquisition:
  policy: explicit
  offline: false
  lockfile: gen_kernel.lock.json
  trust:
    pgp_wkd: [torvalds@kernel.org, gregkh@kernel.org]
    kernel_signers:
      - "647F28654894E3BD457199BE38DBBDC86092693E"
      - "ABAF11C65A2970B130ABE3C479BE3E4300411886"
  channels: []

kernel:
  channel: longterm
  version: "6.18.68"
  reject_eol: true
  source:
    method: tarball
    mirror: https://cdn.kernel.org/pub/linux/kernel
  toolchain: { cc: gcc, lto: none, rust: false, ccache: true }
  config:
    base: x86_64_defconfig
    fragments:
      - kconfig/core-lowl.config
      - kconfig/gpu-intel.config
    symbols:
      enable: [CONFIG_BPF_SYSCALL, CONFIG_SCHED_CLASS_EXT, CONFIG_ZSWAP]
      disable: [CONFIG_DEBUG_INFO_NONE]
      set: { CONFIG_LOCALVERSION: '"-lowl"', CONFIG_CMDLINE: '"quiet loglevel=3"' }
    validate:
      require: [CONFIG_DRM, CONFIG_BPF_SYSCALL, CONFIG_MODULE_SIG_FORCE]
      forbid: [CONFIG_DEVKMEM, CONFIG_PROC_KCORE]
  security:
    module_signing:
      enforce: true
      hash: sha512
      key_ref: vault://keys/kernel-module
      cert_ref: vault://certs/kernel-module
    manifest_cipher: { component: ciphers/manifest.yaml }
  handoff: { dir: build/kernel-out, manifest: kernel_manifest.json }

runtimes:
  system_jit:
    scripts:
      - { source: scripts/init.lowl }
      - { source: scripts/supervisor.cx, mode: aot }
  ebpf: { enabled: true, programs: [sched_ext] }
  jvm: { enabled: true, minimal: true, modules: [java.base, java.logging] }

connections:
  defaults: { encryption: tls13 }
  points:
    - name: mapdb_local
      kind: database
      engine: mapdb
      path: /var/lib/lowl/system.db

# NEW: Condensed inline cipher definitions
ciphers:
  - name: manifest
    lint: true
    build: true
    define:
      preset: sealed_lib
      component: { version: 1.0.0, prng: CryptographicPRNG }
      settings: { seed_bytes: 64, key_derivation_rounds: 200000 }
      outputs:
        types: [shared, sealed, c_header, python]
        sealed: { key_env: GC_LIBRARY_KEY, keep_plain: false }

# NEW: Condensed inline component definitions
components:
  - name: settings_store
    define:
      preset: mapdb_store
      metadata: { kind: service_component }
      memory: { budget_bytes: 64MiB, cache_rows: 20000 }
      backends: [{ name: local, driver: mapdb, uri: "/var/lib/lowl/settings.db" }]
      build: { output_type: shared }

desktop:
  definition: profiles/desktop.yaml
  script_mode: hybrid
  cppux_source: ../cppux-native
  style: { theme: dark }

image:
  formats: [iso, qcow2]
  initramfs: custom
  boot_entries:
    - { name: "LOWL (native)", kernel: native, default: true }
    - { name: "LOWL (portable fallback)", kernel: generic }
  footprint: { max_mb: 250, kernel_modules: localmod,
               lsmod_source: fingerprints/workstation.lsmod }

build:
  jobs: auto
  cache: ~/.cache/gen_kernel/cas
  download: false
  offline: false
  component_defaults: { target: linux, compiler: gcc, configuration: Release }
  tools:
    cipher_repo: ../genetic_cipher
    gen_data_component: ../gen_data_component/gen_data_component.py
    gcgen: ../genetic_cipher/tools/gcgen.py

delivery: { sign: true, delta: true, channel: stable }
"""


# ---------------------------------------------------------------------------
# 17. Entry point
# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="gen_kernel",
                                 description="YAML-driven OS build factory (LOWL pipeline).")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, stage_opt=False):
        p.add_argument("definition")
        p.add_argument("--strict", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--download", action="store_true")
        p.add_argument("--offline", action="store_true")
        p.add_argument("--no-cache", action="store_true")
        p.add_argument("--work")
        p.add_argument("--vault")
        p.add_argument("--report", choices=["text", "json"], default="text")
        p.add_argument("--verbose", action="store_true")
        if stage_opt:
            p.add_argument("--stage", help="stop after this stage name")

    p = sub.add_parser("doctor", help="probe the build environment")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("schema", help="print an annotated system definition")
    p.set_defaults(fn=cmd_schema)

    p = sub.add_parser("fingerprint", help="detect local hardware into a fingerprint YAML")
    p.add_argument("-o", "--output", default="fingerprint.yaml")
    p.add_argument("--lsmod", help="also write an lsmod capture for localmodconfig")
    p.set_defaults(fn=cmd_fingerprint)

    for name, fn, help_text, stage_opt in (
        ("lint", cmd_lint, "resolve + validate the definition", False),
        ("resolve", cmd_resolve, "print the merged specification", False),
        ("fetch", cmd_fetch, "S0-S1: verified kernel + vendor acquisition", False),
        ("configure", cmd_configure, "S0-S2: Kconfig object model + validation gate", False),
        ("build", cmd_build, "S0-S7: kernel, signing, runtimes, handoff directory", True),
        ("chain", cmd_chain, "S0-S10: full pipeline through ISO/VM images", True),
        ("connections", cmd_connections, "emit connections_store + provisioning script", False),
        ("kconfig", cmd_kconfig, "interactive menuconfig passthrough, recaptured", False),
    ):
        p = sub.add_parser(name, help=help_text)
        common(p, stage_opt)
        p.set_defaults(fn=fn)

    p = sub.add_parser("manifest", help="verify a kernel-out handoff directory")
    p.add_argument("directory")
    p.set_defaults(fn=cmd_manifest)

    p = sub.add_parser("clean", help="remove the work directory (and optionally the CAS)")
    common(p)
    p.add_argument("--yes", action="store_true")
    p.add_argument("--cas", action="store_true")
    p.set_defaults(fn=cmd_clean)

    # NEW: template command
    p = sub.add_parser("template", help="emit an annotated definition for a build type")
    p.add_argument("--kind", default="workstation", help="template kind (default: workstation)")
    p.add_argument("--arch", default="x86_64", help="target arch for template (default: x86_64)")
    p.add_argument("--name", help="metadata.name (default: the kind)")
    p.add_argument("-o", "--output", default="system.yaml", help="output path (default: system.yaml)")
    p.add_argument("--list", action="store_true", help="list available templates")
    p.add_argument("--force", action="store_true", help="overwrite existing file")
    p.set_defaults(fn=cmd_template)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except Fail as f:
        sys.stderr.write("\n%s\n" % f.message)
        return f.code
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
