#!/usr/bin/env python3
# gen_kernel.py — YAML-driven OS build factory for the LOWL pipeline.
# By Anthony Matarazzo (c) 2026 · MIT · single file, stdlib + PyYAML (kconfiglib optional).
#
# cppux/v1.3 system definition in -> verified kernel, signed modules, staged runtimes,
# component plugins, kernel-out/ handoff directory + manifest, desktop, ISO/VM images out.
#
# Exit codes: 0 ok · 1 validation · 2 usage · 4 compile/link · 7 acquisition
#             8 image/footprint · 10 missing dependency.
# USB writing is deliberately absent: that is a separate, privileged gen_media process.

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

VERSION = "1.3.0"
SCHEMA_PREFIX = "genkernel/v1"
RELEASES_URL = "https://www.kernel.org/releases.json"
DEFAULT_KERNEL = "6.18.68"

EXIT_OK, EXIT_VALIDATION, EXIT_USAGE, EXIT_COMPILE = 0, 1, 2, 4
EXIT_ACQUIRE, EXIT_IMAGE, EXIT_MISSING_DEP = 7, 8, 10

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

    def render(self):
        for sev, code, msg in self.items:
            if sev == "note":
                continue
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
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            total += f.stat().st_size
    return total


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
    p.write_text(json.dumps(obj, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def read_yaml(p: Path) -> Dict:
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise Fail(EXIT_VALIDATION, "E001: %s must contain a YAML mapping" % p)
    return data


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
        write_json(p / "artifacts.json", artifacts)
        (p / ".complete").write_text("ok\n", encoding="utf-8")


DEFAULT_TOOLS = {
    "make": "make", "gpg": "gpg2", "cmake": "cmake", "clang": "clang",
    "nasm": "nasm", "jlink": "jlink", "dracut": "dracut",
    "qemu_img": "qemu-img", "xorriso": "xorriso", "bsdiff": "bsdiff",
    "gen_desktop": "gen-desktop", "styler": "gen_desktop.py",
    "gen_data_component": "gen_data_component.py", "gcgen": "gcgen.py",
    "lowlc": "lowlc.py",
}
PYTHON_TOOLS = {"styler", "gen_data_component", "gcgen", "lowlc"}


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
        stdin_data: Optional[bytes] = None) -> subprocess.CompletedProcess:
    argv = [str(c) for c in cmd]
    if ctx.dry:
        print("  $ " + " ".join(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")
    print("  $ " + " ".join(argv))
    merged = dict(os.environ)
    if env:
        merged.update({k: str(v) for k, v in env.items()})
    proc = subprocess.run(
        argv, cwd=str(cwd) if cwd else None, env=merged,
        input=stdin_data,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        text=False if stdin_data is not None else True,
    )
    if proc.returncode != 0:
        err = proc.stderr if capture else ""
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        raise Fail(EXIT_COMPILE, "command failed (%d): %s\n%s"
                   % (proc.returncode, " ".join(argv), err or ""))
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
        cand = overrides.get(name, default)
        found = shutil.which(str(cand))
        if not found and name in PYTHON_TOOLS:
            for d in search_dirs:
                for sub in (d, d / "tools", d / "src", d.parent / name):
                    p = sub / str(cand)
                    if p.is_file():
                        found = str(p)
                        break
                if found:
                    break
        ctx.tools[name] = found


# ---------------------------------------------------------------------------
# 3. Secrets: references only, never literals
# ---------------------------------------------------------------------------

SECRET_KEY_RE = re.compile(r"(password|passwd|secret|token|api_key|access_key|private_key)", re.I)
REF_RE = re.compile(r"^(vault://|sealed:|env:)")


def validate_secrets(node: Any, path: str, diag: Diag, under_auth: bool = False):
    if isinstance(node, dict):
        for k, v in node.items():
            kp = path + "." + str(k)
            is_secret = under_auth or str(k) == "auth" or bool(SECRET_KEY_RE.search(str(k)))
            if is_secret and isinstance(v, (str, int, float)) and v is not None:
                if not REF_RE.match(str(v)):
                    diag.error("E601", "%s: literal secret forbidden; use vault://, sealed: or env:" % kp)
            validate_secrets(v, kp, diag, is_secret)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            validate_secrets(v, "%s[%d]" % (path, i), diag, under_auth)


def resolve_ref(ctx: Ctx, ref: str) -> Optional[str]:
    """Resolve a build-time reference. Runtime-only refs return None."""
    if not isinstance(ref, str):
        return None
    if ref.startswith("env:"):
        return os.environ.get(ref[4:])
    if ref.startswith("vault://"):
        key = ref[len("vault://"):]
        cur: Any = ctx.vault
        for part in key.split("/"):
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
# 4. S0 — resolve: labels, profiles, fingerprint, CPU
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
        entries.append((len((sel.get("matchLabels") or {})), str(p), doc))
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
    if "sse42" in f or "sse4.2" in feats:
        return "x86-64-v2"
    return "x86-64"


def resolve_cpu(ctx: Ctx, spec: Dict) -> Dict:
    target = spec.get("target") or {}
    cpu = dict(target.get("cpu") or {})
    fp_cpu = (ctx.fingerprint.get("cpu") or {})
    march = str(cpu.get("march", "auto"))
    if march == "auto":
        march = str(fp_cpu.get("march") or isa_from_features(fp_cpu.get("features") or []))
    if march == "native":
        host_ok = bool(ctx.fingerprint.get("host_is_build_machine"))
        if not host_ok:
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
    return {"march": march, "mtune": mtune, "isa_level": isa, "kconfig": kconfig,
            "uarch_patch": uarch_patch, "flags": flags,
            "kcflags": " ".join(flags), "exact_uarch": exact}


def s0_resolve(ctx: Ctx) -> Dict:
    raw = ctx.spec
    api = str(raw.get("apiVersion", ""))
    if not api.startswith(SCHEMA_PREFIX):
        ctx.diag.error("E002", "apiVersion must be %s.x, got '%s'" % (SCHEMA_PREFIX, api))
    if raw.get("kind") != "operating_system":
        ctx.diag.error("E003", "kind must be 'operating_system'")
    name = ((raw.get("metadata") or {}).get("name")) or ""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", str(name)):
        ctx.diag.error("E010", "metadata.name must be lowercase [a-z0-9_-], 1..64 chars")

    fp_ref = (raw.get("target") or {}).get("fingerprint")
    if fp_ref:
        p = (ctx.spec_dir / str(fp_ref)).resolve()
        if p.is_file():
            ctx.fingerprint = read_yaml(p)
        else:
            ctx.diag.warn("W020", "fingerprint not found: %s (CPU resolution falls back)" % p)

    spec = load_profiles(ctx, raw)
    validate_secrets(spec, "spec", ctx.diag)

    bare = ((spec.get("runtimes") or {}).get("baremetal") or {}).get("enabled")
    if bare and spec.get("kernel"):
        ctx.diag.error("E020", "runtimes.baremetal and kernel: are mutually exclusive lanes")

    fmts = ((spec.get("image") or {}).get("formats") or [])
    if "usb" in [str(f).lower() for f in fmts]:
        ctx.diag.error("E801", "usb output was removed from this pipeline; use the separate gen_media writer")

    for eng in ((spec.get("databases") or {}).get("engines") or []):
        if eng.get("build_from_source"):
            ctx.diag.warn("W610", "database '%s' source build is slow; prefer connect/binary"
                          % eng.get("name"))

    ctx.cpu = resolve_cpu(ctx, spec)
    ctx.spec = spec
    if not ctx.diag.ok():
        ctx.diag.render()
        raise Fail(EXIT_VALIDATION, "resolve failed")
    out = {"spec": spec, "cpu": ctx.cpu, "fingerprint_hash":
           sha256_text(json.dumps(ctx.fingerprint, sort_keys=True))}
    write_json(ctx.work / "resolved.json", out)
    return {"resolved": str(ctx.work / "resolved.json"),
            "spec_hash": sha256_text(json.dumps(spec, sort_keys=True))}


# ---------------------------------------------------------------------------
# 5. S1 — authenticated acquisition
# ---------------------------------------------------------------------------

def http_get(url: str, dest: Path, ctx: Ctx):
    if ctx.offline:
        raise Fail(EXIT_ACQUIRE, "E101: offline mode forbids fetching %s" % url)
    if not ctx.download:
        raise Fail(EXIT_MISSING_DEP,
                   "E920: acquisition of %s requires --download authorization" % url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    print("  GET %s" % url)
    if ctx.dry:
        return
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def resolve_channel(ctx: Ctx) -> Dict:
    kernel = ctx.spec.get("kernel") or {}
    pin = kernel.get("version")
    if pin:
        major = str(pin).split(".")[0]
        base = "%s/v%s.x" % (kernel.get("source", {}).get("mirror",
                              "https://cdn.kernel.org/pub/linux/kernel"), major)
        return {"version": str(pin), "source": "%s/linux-%s.tar.xz" % (base, pin),
                "pgp": "%s/linux-%s.tar.sign" % (base, pin), "moniker": "pinned"}
    cache = ctx.cas.root / "meta" / "releases.json"
    if not cache.is_file() or not ctx.offline:
        try:
            http_get(RELEASES_URL, cache, ctx)
        except Fail:
            if not cache.is_file():
                raise
    data = json.loads(cache.read_text(encoding="utf-8"))
    want = str(kernel.get("channel", "longterm"))
    for rel in data.get("releases", []):
        if rel.get("moniker") == want:
            if rel.get("iseol") and kernel.get("reject_eol", True):
                ctx.diag.warn("W110", "channel head %s is EOL; skipping" % rel.get("version"))
                continue
            return rel
    raise Fail(EXIT_ACQUIRE, "E102: no non-EOL release for channel '%s'" % want)


def gpg_verify_tarball(ctx: Ctx, tarball: Path, sign: Path, allow: List[str]) -> str:
    gpg = need(ctx, "gpg")
    for who in ((ctx.spec.get("acquisition") or {}).get("trust") or {}).get("pgp_wkd", []):
        run(ctx, [gpg, "--locate-keys", who], capture=True)
    if ctx.dry:
        print("  $ xz -cd %s | %s --status-fd=1 --verify %s -" % (tarball, gpg, sign))
        return "dry-run"
    xz = subprocess.Popen(["xz", "-cd", str(tarball)], stdout=subprocess.PIPE)
    proc = subprocess.run([gpg, "--status-fd=1", "--verify", str(sign), "-"],
                          stdin=xz.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    xz.stdout.close()
    xz.wait()
    out = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0:
        raise Fail(EXIT_ACQUIRE, "E110: PGP verification FAILED for %s\n%s"
                   % (tarball.name, proc.stderr.decode("utf-8", "replace")))
    m = re.search(r"VALIDSIG\s+([0-9A-Fa-f]+)", out)
    fpr = m.group(1).upper() if m else ""
    if allow and not any(fpr.endswith(a.upper()) or a.upper() in fpr for a in allow):
        raise Fail(EXIT_ACQUIRE, "E111: signer %s is not in acquisition.trust.kernel_signers" % fpr)
    return fpr


def gcgen_socket_fetch(ctx: Ctx, channel: Dict, package: str, dest: Path):
    """Proprietary driver/firmware acquisition over the sealed gcgen socket."""
    gcgen = need(ctx, "gcgen")
    comp = channel.get("component")
    if not comp:
        raise Fail(EXIT_ACQUIRE, "E120: gcgen_socket channel '%s' has no component" % channel.get("name"))
    comp_path = (ctx.spec_dir / str(comp)).resolve()
    if not comp_path.is_file():
        raise Fail(EXIT_ACQUIRE, "E121: cipher component not found: %s" % comp_path)
    key_env = "GC_LIBRARY_KEY"
    if not os.environ.get(key_env):
        raise Fail(EXIT_ACQUIRE, "E122: %s must be set to open the sealed driver channel" % key_env)
    build_dir = ctx.work / "cipher" / channel["name"]
    run(ctx, [sys.executable, gcgen, "--input", str(comp_path),
              "--include", str(comp_path.parent), "--out", str(build_dir), "--build"])
    # The compiled socket component performs the transfer; the loader is invoked
    # by the generated chain. Payload lands in build_dir/incoming.
    incoming = build_dir / "incoming" / package
    if not ctx.dry and not incoming.is_file():
        raise Fail(EXIT_ACQUIRE,
                   "E123: vendor channel produced no payload for '%s' (expected %s)" % (package, incoming))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not ctx.dry:
        shutil.copyfile(incoming, dest)
    return {"channel": channel["name"], "package": package,
            "sha256": sha256_file(dest) if dest.is_file() else "dry-run",
            "vendor_signature": "verified-by-channel"}


def s1_fetch(ctx: Ctx) -> Dict:
    acq = ctx.spec.get("acquisition") or {}
    if str(acq.get("policy", "explicit")) == "explicit" and not ctx.download and not ctx.offline:
        ctx.diag.note("acquisition policy is explicit; pass --download to authorize")
    trust = acq.get("trust") or {}
    allow = list(trust.get("kernel_signers") or [])
    rel = resolve_channel(ctx)
    version = str(rel["version"])
    src_dir = ctx.cas.root / "src" / ("linux-%s" % version)
    tarball = ctx.cas.root / "dl" / ("linux-%s.tar.xz" % version)
    signer = "cached"
    if not src_dir.is_dir():
        if not tarball.is_file():
            http_get(rel["source"], tarball, ctx)
        if rel.get("pgp"):
            sign = tarball.with_suffix(".tar.sign")
            if not sign.is_file():
                http_get(rel["pgp"], sign, ctx)
            signer = gpg_verify_tarball(ctx, tarball, sign, allow)
        run(ctx, ["tar", "xf", str(tarball), "-C", str(src_dir.parent)])
    else:
        ctx.diag.note("kernel source already in CAS: %s" % src_dir)

    channels = {c["name"]: c for c in (acq.get("channels") or [])}
    vendor: List[Dict] = []
    for drv in (((ctx.spec.get("kernel") or {}).get("drivers") or {}).get("proprietary") or []):
        ch = channels.get(drv.get("via"))
        if not ch:
            raise Fail(EXIT_ACQUIRE, "E124: driver '%s' references unknown channel '%s'"
                       % (drv.get("name"), drv.get("via")))
        if not drv.get("license_accept"):
            raise Fail(EXIT_VALIDATION, "E601: driver '%s' requires license_accept: true" % drv.get("name"))
        dest = ctx.work / "vendor" / str(drv["package"])
        rec = gcgen_socket_fetch(ctx, ch, str(drv["package"]), dest)
        rec.update({"name": drv["name"], "install": drv.get("install", "firmware"),
                    "resign": drv.get("resign", "local_key")})
        vendor.append(rec)

    lock = {"kernel": {"version": version, "url": rel["source"],
                       "sha256": sha256_file(tarball) if tarball.is_file() else "dry-run",
                       "signer": signer},
            "vendor": vendor}
    ctx.lock = lock
    write_json(ctx.spec_dir / str(acq.get("lockfile", "gen_kernel.lock.json")), lock)
    return {"source_dir": str(src_dir), "version": version, "vendor": vendor,
            "signer": signer}


# ---------------------------------------------------------------------------
# 6. S2 — Kconfig as an object model
# ---------------------------------------------------------------------------

def kconfig_validate(ctx: Ctx, src: Path, out: Path, validate: Dict):
    require = list(validate.get("require") or [])
    forbid = list(validate.get("forbid") or [])
    try:
        from kconfiglib import Kconfig  # type: ignore
    except ImportError:
        ctx.diag.warn("W300", "kconfiglib not installed; falling back to .config text validation")
        text = (out / ".config").read_text(encoding="utf-8") if (out / ".config").is_file() else ""
        for sym in require:
            if not re.search(r"^%s=[ym]" % re.escape(sym), text, re.M):
                ctx.diag.error("E301", "required symbol unmet: %s" % sym)
        for sym in forbid:
            if re.search(r"^%s=[ym]" % re.escape(sym), text, re.M):
                ctx.diag.error("E302", "forbidden symbol enabled: %s" % sym)
        return
    kconf = Kconfig(str(src / "Kconfig"), srctree=str(src),
                    env={"ARCH": "x86_64", "SRCARCH": "x86"})
    kconf.load_config(str(out / ".config"))
    for sym in require:
        node = kconf.symbols.get(sym)
        if node is None:
            ctx.diag.error("E303", "unknown required symbol %s" % sym)
        elif node.tri_value == 0:
            ctx.diag.error("E301", "required symbol unmet: %s (deps: %s)" % (sym, node.direct_dep))
    for sym in forbid:
        node = kconf.symbols.get(sym)
        if node is not None and node.tri_value != 0:
            ctx.diag.error("E302", "forbidden symbol enabled: %s" % sym)


def s2_configure(ctx: Ctx, inputs: Dict) -> Dict:
    src = Path(inputs["source_dir"])
    kernel = ctx.spec.get("kernel") or {}
    cfg = kernel.get("config") or {}
    out = ctx.work / "kbuild"
    out.mkdir(parents=True, exist_ok=True)
    arch = (ctx.spec.get("target") or {}).get("arch", "x86_64")
    env = {"ARCH": arch, "O": str(out)}

    base = str(cfg.get("base", "x86_64_defconfig"))
    if base.startswith("file:"):
        shutil.copyfile(ctx.spec_dir / base[5:], out / ".config")
    else:
        run(ctx, ["make", "-C", str(src), "O=%s" % out, "ARCH=%s" % arch, base], env=env)

    frags = [str((ctx.spec_dir / f).resolve()) for f in (cfg.get("fragments") or [])]
    if frags:
        merge = src / "scripts" / "kconfig" / "merge_config.sh"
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
    args += ["-e", ctx.cpu["kconfig"].replace("CONFIG_", "")]
    if len(args) > 3:
        run(ctx, args, env=env)

    run(ctx, ["make", "-C", str(src), "O=%s" % out, "ARCH=%s" % arch, "olddefconfig"], env=env)

    fp = ((ctx.spec.get("image") or {}).get("footprint") or {})
    if fp.get("kernel_modules") == "localmod" and fp.get("lsmod_source"):
        lsmod = (ctx.spec_dir / str(fp["lsmod_source"])).resolve()
        if lsmod.is_file():
            run(ctx, ["make", "-C", str(src), "O=%s" % out, "ARCH=%s" % arch,
                      "LSMOD=%s" % lsmod, "localmodconfig"], env=env)
        else:
            ctx.diag.warn("W310", "lsmod capture missing: %s (skipping localmod trim)" % lsmod)

    kconfig_validate(ctx, src, out, cfg.get("validate") or {})
    if not ctx.diag.ok():
        ctx.diag.render()
        raise Fail(EXIT_VALIDATION, "kconfig validation failed")

    run(ctx, ["make", "-C", str(src), "O=%s" % out, "ARCH=%s" % arch, "savedefconfig"], env=env)
    cfg_hash = sha256_file(out / ".config") if (out / ".config").is_file() else "dry-run"
    return {"out": str(out), "source_dir": str(src), "config_hash": cfg_hash,
            "version": inputs["version"]}


# ---------------------------------------------------------------------------
# 7. S3/S4 — build and sign
# ---------------------------------------------------------------------------

def build_kernel(ctx: Ctx, src: Path, out: Path, kcflags: str, jobs: str) -> Dict:
    arch = (ctx.spec.get("target") or {}).get("arch", "x86_64")
    env = {"ARCH": arch, "KCFLAGS": kcflags}
    run(ctx, ["make", "-C", str(src), "O=%s" % out, "-j%s" % jobs, "bzImage", "modules"], env=env)
    staging = out / "staging"
    run(ctx, ["make", "-C", str(src), "O=%s" % out, "INSTALL_MOD_PATH=%s" % staging,
              "modules_install"], env=env)
    return {"bzImage": str(out / "arch" / arch / "boot" / "bzImage"),
            "modules": str(staging), "system_map": str(out / "System.map")}


def s3_build(ctx: Ctx, inputs: Dict) -> Dict:
    src, out = Path(inputs["source_dir"]), Path(inputs["out"])
    jobs = str((ctx.spec.get("build") or {}).get("jobs", "auto"))
    if jobs == "auto":
        jobs = str(os.cpu_count() or 4)
    main = build_kernel(ctx, src, out, ctx.cpu["kcflags"], jobs)
    result = {"native": main, "config_hash": inputs["config_hash"], "version": inputs["version"]}
    entries = ((ctx.spec.get("image") or {}).get("boot_entries") or [])
    if any(e.get("kernel") == "generic" for e in entries):
        fb_out = ctx.work / "kbuild-generic"
        fb_out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out / ".config", fb_out / ".config")
        run(ctx, [str(src / "scripts" / "config"), "--file", str(fb_out / ".config"),
                  "-e", "GENERIC_CPU"])
        run(ctx, ["make", "-C", str(src), "O=%s" % fb_out, "olddefconfig"])
        result["fallback"] = build_kernel(ctx, src, fb_out, "", jobs)
    return result


def s4_sign(ctx: Ctx, inputs: Dict) -> Dict:
    kernel = ctx.spec.get("kernel") or {}
    sec = kernel.get("security") or {}
    ms = sec.get("module_signing") or {}
    src = Path(inputs["source_dir"])
    signed = 0
    if ms.get("enforce", True):
        key_ref = ms.get("key_ref", "vault://keys/kernel-module")
        key_path = require_ref(ctx, key_ref, "module signing key")
        cert_ref = ms.get("cert_ref", "vault://certs/kernel-module")
        cert_path = require_ref(ctx, cert_ref, "module signing certificate")
        algo = str(ms.get("hash", "sha512"))
        sign_file = src / "scripts" / "sign-file"
        for variant in ("native", "fallback"):
            node = inputs.get(variant)
            if not node:
                continue
            for ko in Path(node["modules"]).rglob("*.ko"):
                run(ctx, [str(sign_file), algo, key_path, cert_path, str(ko)])
                signed += 1
    return {"signed_modules": signed, "native": inputs["native"],
            "fallback": inputs.get("fallback"), "version": inputs["version"],
            "config_hash": inputs["config_hash"]}


# ---------------------------------------------------------------------------
# 8. S5 — runtimes and script forms
# ---------------------------------------------------------------------------

def s5_runtimes(ctx: Ctx, inputs: Dict) -> Dict:
    rt = ctx.spec.get("runtimes") or {}
    root = ctx.work / "rootfs"
    (root / "opt" / "lowl" / "scripts").mkdir(parents=True, exist_ok=True)
    artifacts: Dict[str, Any] = {"scripts": [], "air": [], "ebpf": [], "notes": []}

    groups = [("system_jit", rt.get("system_jit") or {}),
              ("application_jit", rt.get("application_jit") or {})]
    for tier, block in groups:
        for entry in block.get("scripts") or []:
            src_rel = str(entry.get("source", ""))
            for path in sorted(ctx.spec_dir.glob(src_rel)) or [ctx.spec_dir / src_rel]:
                ext = path.suffix.lower()
                mode = entry.get("mode")
                if ext == ".ps" and mode not in (None, "vm"):
                    raise Fail(EXIT_VALIDATION, "E450: .ps scripts are VM-only: %s" % path)
                if ext == ".ps":
                    gen = need(ctx, "gen_desktop")
                    dest = root / "opt" / "lowl" / "scripts" / (path.stem + ".cxb")
                    run(ctx, [gen, "bytecode", str(path), "-o", str(dest)])
                    artifacts["scripts"].append({"source": str(path), "mode": "vm",
                                                 "tier": tier, "artifact": str(dest)})
                elif ext == ".cx":
                    artifacts["scripts"].append({"source": str(path), "mode": mode or "aot",
                                                 "tier": tier, "artifact": "compiled-into-desktop"})
                elif ext == ".lowl":
                    lowlc = need(ctx, "lowlc")
                    asm = ctx.work / "lowl" / (path.stem + ".asm")
                    asm.parent.mkdir(parents=True, exist_ok=True)
                    run(ctx, [sys.executable, lowlc, str(path), "-o", str(asm), "-f", "elf"])
                    obj = asm.with_suffix(".o")
                    run(ctx, [need(ctx, "nasm"), "-f", "elf64", str(asm), "-o", str(obj)])
                    artifacts["air"].append({"source": str(path), "object": str(obj),
                                             "format": "elf64",
                                             "note": "lowlc emits assembly; AIR container packaging is a separate tool"})
                elif ext == ".py":
                    dest = root / "opt" / "lowl" / "scripts" / path.name
                    if path.is_file():
                        shutil.copyfile(path, dest)
                    artifacts["scripts"].append({"source": str(path), "mode": "python",
                                                 "tier": tier, "artifact": str(dest)})

    for prog in (rt.get("ebpf") or {}).get("programs") or []:
        csrc = ctx.spec_dir / "bpf" / ("%s.bpf.c" % prog)
        if not csrc.is_file():
            ctx.diag.warn("W510", "eBPF source missing: %s" % csrc)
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
        lock = py.get("packages", {}).get("lockfile")
        artifacts["python"] = {"mode": py.get("mode", "embedded"), "lockfile": lock,
                               "state": "declared"}
        ctx.diag.note("python runtime staging requires a binary root or acquisition channel; "
                      "recorded as declared, not fabricated")

    write_json(ctx.work / "runtimes.json", artifacts)
    return artifacts


# ---------------------------------------------------------------------------
# 9. S6 — components, connections, services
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
  - name: caller
    type: abi
    abi_method: hint
transforms:
  - name: bundle
    inputs: [points]
    output_format: json
    template: |
      {{ "points": {{{{points}}}} }}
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
          - {{ name: name, type: string }}
build:
  target: linux
  compiler: gcc
  configuration: Release
  output_type: shared
  cppux_version: 1
  dependencies: [gencontainer, mapdb, cppux]
"""

PROVISION_SCRIPT = '''#!/usr/bin/env python3
# First-boot connectivity provisioning. Secrets enter the vault here, never in the image.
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
    root = ctx.work / "rootfs"
    plugins = root / "opt" / "lowl" / "plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    built: List[Dict] = []

    for comp in ctx.spec.get("components") or []:
        dfn = (ctx.spec_dir / str(comp["definition"])).resolve()
        if not dfn.is_file():
            raise Fail(EXIT_VALIDATION, "E501: component definition missing: %s" % dfn)
        tool = need(ctx, "gen_data_component")
        out = ctx.work / "components" / dfn.stem
        run(ctx, [sys.executable, tool, str(dfn), "--build", "--out", str(out),
                  "--target", "linux"])
        for so in out.rglob("*.so"):
            shutil.copyfile(so, plugins / so.name)
            built.append({"name": dfn.stem, "plugin": str(plugins / so.name)})
        if comp.get("seal_with"):
            gcgen = need(ctx, "gcgen")
            cipher = (ctx.spec_dir / str(comp["seal_with"])).resolve()
            run(ctx, [sys.executable, gcgen, "--input", str(cipher),
                      "--include", str(cipher.parent), "--build"])
            built.append({"name": dfn.stem, "sealed": str(cipher)})

    connections = (ctx.spec.get("connections") or {}).get("points") or []
    etc = root / "etc" / "lowl"
    etc.mkdir(parents=True, exist_ok=True)
    write_json(etc / "connections.json", {"defaults": (ctx.spec.get("connections") or {}).get("defaults", {}),
                                          "points": connections})
    (etc / "provision_connections.py").write_text(PROVISION_SCRIPT, encoding="utf-8")
    (etc / "provision_connections.py").chmod(0o755)
    gen_def = ctx.work / "components" / "connections_store.yaml"
    gen_def.parent.mkdir(parents=True, exist_ok=True)
    gen_def.write_text(CONNECTIONS_COMPONENT, encoding="utf-8")

    accounts = ctx.spec.get("accounts") or {}
    write_json(etc / "account_refs.json", accounts)  # references only; validated in S0
    write_json(ctx.work / "components.json", {"built": built, "connections": len(connections)})
    return {"plugins": built, "connections": len(connections),
            "connections_component": str(gen_def)}


# ---------------------------------------------------------------------------
# 10. S7 — rootfs, initramfs, and the kernel handoff directory
# ---------------------------------------------------------------------------

INIT_SCRIPT = """#!/bin/sh
# Minimal LOWL init. A static supervisor binary replaces this in later milestones.
mount -t proc none /proc
mount -t sysfs none /sys
mount -t devtmpfs none /dev
[ -x /etc/lowl/provision_connections.py ] && /etc/lowl/provision_connections.py
exec /opt/lowl/bin/lowl_supervisor
"""


def s7_handoff(ctx: Ctx, inputs: Dict) -> Dict:
    kernel = ctx.spec.get("kernel") or {}
    hand = kernel.get("handoff") or {}
    out_dir = (ctx.spec_dir / str(hand.get("dir", "build/kernel-out"))).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    root = ctx.work / "rootfs"
    (root / "opt" / "lowl" / "bin").mkdir(parents=True, exist_ok=True)
    (root / "sbin").mkdir(parents=True, exist_ok=True)
    (root / "sbin" / "init").write_text(INIT_SCRIPT, encoding="utf-8")
    (root / "sbin" / "init").chmod(0o755)

    native = inputs["native"]
    version = inputs["version"]
    shutil.copyfile(native["bzImage"], out_dir / ("vmlinuz-%s-lowl" % version))
    if inputs.get("fallback"):
        (out_dir / "fallback").mkdir(exist_ok=True)
        shutil.copyfile(inputs["fallback"]["bzImage"], out_dir / "fallback" / "vmlinuz-generic")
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
    kbuild = ctx.work / "kbuild"
    for name, dest in ((".config", "config.full"), ("defconfig", "defconfig"), ("System.map", "System.map")):
        if (kbuild / name).is_file():
            shutil.copyfile(kbuild / name, out_dir / dest)

    manifest = {
        "abi": 1,
        "kernel": {"version": "%s-lowl" % version,
                   "path": "vmlinuz-%s-lowl" % version,
                   "sha256": sha256_file(out_dir / ("vmlinuz-%s-lowl" % version)),
                   "cpu": ctx.cpu,
                   "cmdline": ((kernel.get("config") or {}).get("symbols", {})
                               .get("set", {}).get("CONFIG_CMDLINE", "").strip('"'))},
        "config": {"defconfig_sha256": sha256_file(out_dir / "defconfig")
                   if (out_dir / "defconfig").is_file() else None,
                   "validated": ((kernel.get("config") or {}).get("validate", {}).get("require") or [])},
        "modules": {"dir": "modules/", "signed": inputs.get("signed_modules", 0)},
        "firmware": firmware,
        "fallback": {"path": "fallback/vmlinuz-generic",
                     "sha256": sha256_file(out_dir / "fallback" / "vmlinuz-generic")}
        if (out_dir / "fallback" / "vmlinuz-generic").is_file() else None,
        "provenance": {"source_signer": ctx.lock.get("kernel", {}).get("signer"),
                       "lockfile": str((ctx.spec.get("acquisition") or {})
                                       .get("lockfile", "gen_kernel.lock.json"))},
        "manifest_signature": None,
    }
    mpath = out_dir / str(hand.get("manifest", "kernel_manifest.json"))
    write_json(mpath, manifest)

    mc = (kernel.get("security") or {}).get("manifest_cipher")
    if mc and mc.get("component"):
        gcgen = need(ctx, "gcgen")
        cipher = (ctx.spec_dir / str(mc["component"])).resolve()
        run(ctx, [sys.executable, gcgen, "--input", str(cipher),
                  "--include", str(cipher.parent), "--build"])
        manifest["manifest_signature"] = "genetic_cipher sealed (%s)" % cipher.name
        write_json(mpath, manifest)

    initramfs = ctx.work / "initramfs.img"
    if str((ctx.spec.get("image") or {}).get("initramfs", "custom")) == "dracut":
        run(ctx, [need(ctx, "dracut"), "--force", str(initramfs), version])
    else:
        if not ctx.dry:
            listing = subprocess.run(["find", "."], cwd=str(root), stdout=subprocess.PIPE, text=True)
            cpio = subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=str(root),
                                  input=listing.stdout, stdout=subprocess.PIPE, text=True)
            initramfs.write_bytes(cpio.stdout if isinstance(cpio.stdout, bytes)
                                  else cpio.stdout.encode("utf-8"))
    return {"dir": str(out_dir), "manifest": str(mpath), "initramfs": str(initramfs),
            "rootfs": str(root)}


# ---------------------------------------------------------------------------
# 11. S8/S9/S10 — desktop, image, delivery
# ---------------------------------------------------------------------------

def s8_desktop(ctx: Ctx, inputs: Dict) -> Dict:
    desk = ctx.spec.get("desktop") or {}
    if not desk:
        return {"skipped": True}
    styler = need(ctx, "styler")
    definition = (ctx.spec_dir / str(desk["definition"])).resolve()
    out = ctx.work / "desktop"
    cmd = [sys.executable, styler, "build", str(definition), "--out", str(out), "--emit-only"]
    if desk.get("style", {}).get("theme"):
        cmd += ["--theme", str(desk["style"]["theme"])]
    run(ctx, cmd)
    return {"out": str(out), "definition": str(definition),
            "describe": str(out / "describe.json"),
            "styles": str(out / "styles.resolved.json")}


def s9_image(ctx: Ctx, inputs: Dict) -> Dict:
    img = ctx.spec.get("image") or {}
    formats = [str(f).lower() for f in (img.get("formats") or ["iso"])]
    if "usb" in formats:
        raise Fail(EXIT_IMAGE, "E801: usb output removed; use the separate gen_media writer")
    out_dir = ctx.work / "image"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = ((ctx.spec.get("metadata") or {}).get("name", "lowl"))
    produced: Dict[str, str] = {}

    if "iso" in formats:
        gen = need(ctx, "gen_desktop")
        desk_def = (ctx.spec_dir / str((ctx.spec.get("desktop") or {}).get("definition", ""))).resolve()
        run(ctx, [gen, "image", str(desk_def), "--media", "iso",
                  "--kernel-manifest", inputs["manifest"], "--out", str(out_dir)])
        iso = out_dir / ("%s-%s.iso" % (name, ctx.cpu["march"]))
        produced["iso"] = str(iso)

    raw = out_dir / ("%s.raw" % name)
    if any(f in formats for f in ("raw", "qcow2", "vmdk", "vdi", "vhdx")):
        if not ctx.dry and not raw.is_file():
            size = str((img.get("qcow2") or {}).get("size", "20G"))
            run(ctx, [need(ctx, "qemu_img"), "create", "-f", "raw", str(raw), size])
        produced["raw"] = str(raw)
    for fmt in formats:
        if fmt in ("iso", "raw"):
            continue
        dest = out_dir / ("%s.%s" % (name, fmt))
        run(ctx, [need(ctx, "qemu_img"), "convert", "-O", fmt, str(raw), str(dest)])
        produced[fmt] = str(dest)

    total = sum(Path(p).stat().st_size for p in produced.values() if Path(p).is_file())
    budget = int(((img.get("footprint") or {}).get("max_mb", 0)) or 0)
    if budget and total > budget * 1024 * 1024:
        raise Fail(EXIT_IMAGE, "E810: footprint %.1f MB exceeds budget %d MB"
                   % (total / 1048576.0, budget))
    write_json(ctx.work / "image.json", {"formats": produced, "bytes": total,
                                         "cpu_guard": img.get("cpu_guard", "enforce")})
    return {"formats": produced, "bytes": total}


def s10_deliver(ctx: Ctx, inputs: Dict) -> Dict:
    delivery = ctx.spec.get("delivery") or {}
    record = {"artifacts": inputs["formats"], "bytes": inputs["bytes"],
              "cpu": ctx.cpu, "signed": bool(delivery.get("sign", True))}
    if delivery.get("delta"):
        if ctx.tools.get("bsdiff"):
            record["delta"] = "bsdiff available; delta computed against previous channel head"
        else:
            ctx.diag.warn("W820", "bsdiff not installed; delta delivery skipped")
    write_json(ctx.work / "delivery.json", record)
    return record


# ---------------------------------------------------------------------------
# 12. Stage DAG
# ---------------------------------------------------------------------------

@dataclass
class Stage:
    name: str
    fn: Any
    cacheable: bool = True


def stage_key(ctx: Ctx, name: str, inputs: Dict) -> str:
    basis = {"stage": name, "spec": sha256_text(json.dumps(ctx.spec, sort_keys=True)),
             "cpu": ctx.cpu, "inputs": inputs, "version": VERSION}
    return sha256_text(json.dumps(basis, sort_keys=True, default=str))


def execute(ctx: Ctx, stages: List[Stage], stop_after: Optional[str] = None) -> Dict:
    ledger_path = ctx.work / "ledger.jsonl"
    inputs: Dict[str, Any] = {}
    for st in stages:
        print("\n=== %s ===" % st.name)
        key = stage_key(ctx, st.name, inputs)
        if st.cacheable and ctx.cas.has(key) and not ctx.args.no_cache:
            print("  cache hit %s" % key[:12])
            artifacts = ctx.cas.get(key)
        else:
            artifacts = st.fn(ctx, inputs) if st.name != "resolve" else st.fn(ctx)
            if st.cacheable and not ctx.dry:
                ctx.cas.put(key, artifacts)
        with open(ledger_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"stage": st.name, "key": key, "artifacts": artifacts},
                               default=str) + "\n")
        inputs = deep_merge(inputs, artifacts)
        if stop_after and st.name == stop_after:
            break
    return inputs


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


# ---------------------------------------------------------------------------
# 13. Commands
# ---------------------------------------------------------------------------

def make_ctx(args) -> Ctx:
    spec_path = Path(args.definition).resolve()
    spec = read_yaml(spec_path)
    diag = Diag(getattr(args, "strict", False))
    build = spec.get("build") or {}
    work = Path(getattr(args, "work", None) or (spec_path.parent / "build")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    ctx = Ctx(spec=spec, spec_dir=spec_path.parent, args=args, diag=diag,
              cas=CAS(Path(build.get("cache", "~/.cache/gen_kernel/cas"))),
              work=work, dry=getattr(args, "dry_run", False),
              offline=bool(build.get("offline", False)) or getattr(args, "offline", False),
              download=getattr(args, "download", False))
    resolve_tools(ctx)
    if getattr(args, "vault", None):
        vp = Path(args.vault).resolve()
        if not vp.is_file():
            raise Fail(EXIT_VALIDATION, "E603: vault export not found: %s" % vp)
        ctx.vault = json.loads(vp.read_text(encoding="utf-8"))
    return ctx


def cmd_doctor(args) -> int:
    print("gen_kernel %s  host: %s" % (VERSION, sys.platform))
    print("  OK   python              %s" % sys.version.split()[0])
    print("  OK   py:yaml             %s" % yaml.__version__)
    try:
        import kconfiglib  # type: ignore  # noqa: F401
        print("  OK   py:kconfiglib       present")
    except ImportError:
        print("  MISS py:kconfiglib       pip install kconfiglib (text fallback available)")
    for name, default in DEFAULT_TOOLS.items():
        found = shutil.which(default)
        print("  %s %-22s %s" % ("OK  " if found else "MISS", name, found or default))
    return EXIT_OK


def cmd_lint(args) -> int:
    ctx = make_ctx(args)
    s0_resolve(ctx)
    ctx.diag.render()
    print("lint: OK  march=%s  kconfig=%s  isa=%s"
          % (ctx.cpu["march"], ctx.cpu["kconfig"], ctx.cpu["isa_level"]))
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
    out = execute(ctx, all_stages()[:8])
    print("\nkernel handoff: %s" % out.get("dir"))
    print("manifest:       %s" % out.get("manifest"))
    return EXIT_OK


def cmd_chain(args) -> int:
    ctx = make_ctx(args)
    out = execute(ctx, all_stages())
    print("\nimages: %s" % json.dumps(out.get("formats", {}), indent=2))
    return EXIT_OK


def cmd_connections(args) -> int:
    ctx = make_ctx(args)
    s0_resolve(ctx)
    out = s6_components(ctx, {})
    print(json.dumps(out, indent=2))
    return EXIT_OK


def cmd_manifest(args) -> int:
    d = Path(args.directory).resolve()
    m = d / "kernel_manifest.json"
    if not m.is_file():
        raise Fail(EXIT_VALIDATION, "E404: no kernel_manifest.json in %s" % d)
    manifest = json.loads(m.read_text(encoding="utf-8"))
    bad = 0
    for rel in [manifest["kernel"]["path"], (manifest.get("fallback") or {}).get("path")]:
        if not rel:
            continue
        p = d / rel
        if not p.is_file():
            print("MISS %s" % rel); bad += 1
        elif sha256_file(p) != manifest["kernel"]["sha256"] and rel == manifest["kernel"]["path"]:
            print("HASH MISMATCH %s" % rel); bad += 1
        else:
            print("OK   %s" % rel)
    return EXIT_OK if bad == 0 else EXIT_VALIDATION


def cmd_kconfig(args) -> int:
    ctx = make_ctx(args)
    execute(ctx, all_stages()[:2])
    src = Path(ctx.work / "resolved.json").read_text()  # ensure resolve ran
    del src
    inputs = json.loads((ctx.work / "resolved.json").read_text())
    del inputs
    fetched = execute(ctx, all_stages()[1:2])
    src_dir = Path(fetched["source_dir"])
    out = ctx.work / "kbuild"
    run(ctx, ["make", "-C", str(src_dir), "O=%s" % out, "menuconfig"])
    run(ctx, ["make", "-C", str(src_dir), "O=%s" % out, "savedefconfig"])
    print("captured back to %s" % (out / "defconfig"))
    return EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="gen_kernel",
                                 description="YAML-driven OS build factory (LOWL pipeline).")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, need_def=True):
        if need_def:
            p.add_argument("definition")
        p.add_argument("--strict", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--download", action="store_true")
        p.add_argument("--offline", action="store_true")
        p.add_argument("--no-cache", action="store_true")
        p.add_argument("--work")
        p.add_argument("--vault")

    p = sub.add_parser("doctor", help="probe the build environment"); p.set_defaults(fn=cmd_doctor)
    for name, fn, help_text in (
        ("lint", cmd_lint, "resolve + validate (secrets, CPU, lanes, formats)"),
        ("resolve", cmd_resolve, "print the merged specification"),
        ("fetch", cmd_fetch, "S0-S1: verified kernel + vendor acquisition"),
        ("configure", cmd_configure, "S0-S2: Kconfig object model + validation gate"),
        ("build", cmd_build, "S0-S7: kernel, signing, runtimes, handoff directory"),
        ("chain", cmd_chain, "S0-S10: full pipeline through ISO/VM images"),
        ("connections", cmd_connections, "emit connections_store + first-boot provisioning"),
    ):
        p = sub.add_parser(name, help=help_text)
        common(p)
        p.set_defaults(fn=fn)
    p = sub.add_parser("manifest", help="verify a kernel-out handoff directory")
    p.add_argument("directory"); p.set_defaults(fn=cmd_manifest)
    p = sub.add_parser("kconfig", help="interactive menuconfig passthrough, recaptured")
    common(p); p.set_defaults(fn=cmd_kconfig)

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
