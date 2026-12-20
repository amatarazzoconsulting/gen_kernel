#!/usr/bin/env python3
# gen_kernel.py — YAML-driven Linux/LOWL kernel build orchestrator.
# Copyright (c) 2026 Anthony Matarazzo. MIT License.
#
# Python 3.10+. Required: PyYAML. Optional: kconfiglib.
# This program builds and stages a real Linux kernel; it never labels an
# empty disk image or an unbuilt runtime as a completed operating system.

from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VERSION = "1.4.0"
SCHEMA_PREFIX = "genkernel/v1"
KERNEL_MIRROR = "https://cdn.kernel.org/pub/linux/kernel"
EXIT_OK, EXIT_VALIDATION, EXIT_USAGE, EXIT_BUILD = 0, 1, 2, 4
EXIT_ACQUIRE, EXIT_IMAGE, EXIT_DEP = 7, 8, 10

try:
    import yaml
except ImportError:
    print("E900: PyYAML required: python3 -m pip install PyYAML", file=sys.stderr)
    raise SystemExit(EXIT_DEP)


class GenKernelError(Exception):
    def __init__(self, message: str, code: int = EXIT_VALIDATION):
        super().__init__(message)
        self.code = code


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_json(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise GenKernelError(f"E001: cannot read YAML {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise GenKernelError(f"E001: {path} must contain a YAML mapping")
    return data


def contained_path(root: Path, value: str, what: str, *, must_exist=False) -> Path:
    p = (root / value).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        raise GenKernelError(f"E011: {what} escapes the definition directory: {value}")
    if must_exist and not p.exists():
        raise GenKernelError(f"E012: {what} does not exist: {p}")
    return p


def deep_merge(base: dict, overlay: dict) -> dict:
    """Recursive mapping merge. Lists replace by default; append is explicit via {+items: []}."""
    out = dict(base or {})
    for key, value in (overlay or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        elif isinstance(value, dict) and set(value) == {"+items"}:
            prior = out.get(key, [])
            if not isinstance(prior, list) or not isinstance(value["+items"], list):
                raise GenKernelError(f"E013: +items merge requires lists at {key}")
            out[key] = prior + value["+items"]
        else:
            out[key] = value
    return out


SECRET_RE = re.compile(r"(password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)", re.I)
REF_RE = re.compile(r"^(vault://|sealed:|env:)[^\s]+$")


def validate_secret_refs(node: Any, path="spec") -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            current = f"{path}.{key}"
            if SECRET_RE.search(str(key)) and value is not None:
                vals = value if isinstance(value, list) else [value]
                for item in vals:
                    if not isinstance(item, str) or not REF_RE.match(item):
                        raise GenKernelError(
                            f"E601: {current} must be a reference (vault://, sealed:, or env:), never a literal"
                        )
            validate_secret_refs(value, current)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            validate_secret_refs(value, f"{path}[{i}]")


def merge_profiles(spec: dict, spec_dir: Path) -> dict:
    labels = (spec.get("metadata") or {}).get("labels") or {}
    profiles = []
    for ref in spec.get("profiles") or []:
        p = contained_path(spec_dir, str(ref), "profile", must_exist=True)
        doc = load_yaml(p)
        selector = doc.get("selector") or {}
        wanted = selector.get("matchLabels") or {}
        if any(str(labels.get(k)) != str(v) for k, v in wanted.items()):
            continue
        profiles.append((int(doc.get("priority", 0)), len(wanted), str(p), doc))
    profiles.sort(key=lambda item: (item[0], item[1], item[2]))
    result = dict(spec)
    for _, _, _, doc in profiles:
        result = deep_merge(result, doc.get("overlay") or {})
    return result


ARCHES = {
    "x86_64": {"make_arch": "x86", "image": "arch/x86/boot/bzImage",
               "defconfig": "x86_64_defconfig", "cpu_kconfig": "GENERIC_CPU"},
    "aarch64": {"make_arch": "arm64", "image": "arch/arm64/boot/Image",
                "defconfig": "defconfig", "cpu_kconfig": None},
    "arm64": {"make_arch": "arm64", "image": "arch/arm64/boot/Image",
              "defconfig": "defconfig", "cpu_kconfig": None},
    "riscv64": {"make_arch": "riscv", "image": "arch/riscv/boot/Image",
                "defconfig": "defconfig", "cpu_kconfig": None},
}
CPU_BASELINES = {"x86-64", "x86-64-v2", "x86-64-v3", "x86-64-v4", "generic", "native"}


def host_cpu_features() -> set[str]:
    features = set()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(errors="ignore").splitlines():
            if line.lower().startswith(("flags", "features")) and ":" in line:
                features.update(line.split(":", 1)[1].split())
                break
    return features


def resolve_cpu(spec: dict, fingerprint: dict) -> dict:
    target = spec.get("target") or {}
    cpu = target.get("cpu") or {}
    arch = str(target.get("arch", "x86_64"))
    march = str(cpu.get("march", "generic"))
    if march == "auto":
        fp = fingerprint.get("cpu") or {}
        march = str(fp.get("march") or "generic")
        if march == "generic":
            f = {str(x).lower().replace(".", "") for x in fp.get("features", [])}
            if not f:
                f = host_cpu_features()
            march = "x86-64-v4" if "avx512f" in f else (
                "x86-64-v3" if "avx2" in f else (
                    "x86-64-v2" if "sse42" in f or "sse4_2" in f else "x86-64"))
    if arch != "x86_64":
        march = "generic"
    if march not in CPU_BASELINES and not re.fullmatch(r"[A-Za-z0-9_.+-]+", march):
        raise GenKernelError(f"E201: invalid CPU march: {march}")
    if march == "native" and not bool(fingerprint.get("host_is_build_machine", False)):
        raise GenKernelError("E202: march=native requires fingerprint.host_is_build_machine: true")
    mtune = str(cpu.get("mtune", "generic" if march == "native" else march))
    flags = []
    if arch == "x86_64" and march not in ("generic", "native"):
        flags.append(f"-march={march}")
    if arch == "x86_64" and mtune not in ("generic", "native"):
        flags.append(f"-mtune={mtune}")
    flags.extend(str(x) for x in cpu.get("flags_extra", []))
    return {"arch": arch, "march": march, "mtune": mtune, "flags": flags,
            "kcflags": " ".join(flags), "kconfig": ARCHES[arch]["cpu_kconfig"]}


@dataclass
class Context:
    definition: Path
    spec: dict
    work: Path
    cache: Path
    dry_run: bool = False
    offline: bool = False
    download: bool = False
    no_cache: bool = False
    tools: dict = field(default_factory=dict)
    fingerprint: dict = field(default_factory=dict)
    cpu: dict = field(default_factory=dict)
    resolved: dict = field(default_factory=dict)
    lock: dict = field(default_factory=dict)

    @property
    def root(self) -> Path:
        return self.definition.parent


def command(ctx: Context, args: list[str], *, cwd: Path | None = None,
            env: dict | None = None, capture=False) -> subprocess.CompletedProcess:
    argv = [str(x) for x in args]
    print("  $", " ".join(argv))
    if ctx.dry_run:
        return subprocess.CompletedProcess(argv, 0, b"" if capture else None, b"" if capture else None)
    merged = os.environ.copy()
    merged.update({"LC_ALL": "C", "TZ": "UTC"})
    if env:
        merged.update({str(k): str(v) for k, v in env.items()})
    try:
        proc = subprocess.run(argv, cwd=str(cwd) if cwd else None, env=merged,
                              check=False, text=False, stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.PIPE if capture else None)
    except FileNotFoundError as exc:
        raise GenKernelError(f"E920: required executable not found: {argv[0]}", EXIT_DEP) from exc
    if proc.returncode:
        stderr = (proc.stderr or b"").decode("utf-8", "replace") if capture else ""
        raise GenKernelError(f"E921: command exited {proc.returncode}: {' '.join(argv)}\n{stderr}", EXIT_BUILD)
    return proc


def tool(ctx: Context, name: str, default: str | None = None) -> str:
    configured = ((ctx.spec.get("build") or {}).get("tools") or {}).get(name)
    found = shutil.which(str(configured or default or name))
    if not found:
        raise GenKernelError(f"E920: missing tool '{configured or default or name}'", EXIT_DEP)
    return found


def validate_spec(spec: dict) -> None:
    api = str(spec.get("apiVersion", ""))
    if not api.startswith(SCHEMA_PREFIX + "/") and api != SCHEMA_PREFIX:
        raise GenKernelError(f"E002: apiVersion must be {SCHEMA_PREFIX} or {SCHEMA_PREFIX}/...")
    if spec.get("kind") != "operating_system":
        raise GenKernelError("E003: kind must be operating_system")
    name = str((spec.get("metadata") or {}).get("name", ""))
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
        raise GenKernelError("E004: metadata.name must be lowercase [a-z0-9_-], 1..64 chars")
    arch = str((spec.get("target") or {}).get("arch", "x86_64"))
    if arch not in ARCHES:
        raise GenKernelError(f"E005: unsupported target.arch {arch}; supported: {', '.join(ARCHES)}")
    formats = [str(x).lower() for x in ((spec.get("image") or {}).get("formats") or [])]
    if "usb" in formats:
        raise GenKernelError("E801: USB writing is intentionally delegated to gen_media", EXIT_IMAGE)
    validate_secret_refs(spec)


def load_context(args) -> Context:
    definition = Path(args.definition).expanduser().resolve()
    spec = load_yaml(definition)
    spec = merge_profiles(spec, definition.parent)
    validate_spec(spec)
    build = spec.get("build") or {}
    work = Path(args.work or build.get("work_dir") or definition.parent / "build").expanduser().resolve()
    cache = Path(build.get("cache", "~/.cache/gen_kernel/cas")).expanduser()
    ctx = Context(definition, spec, work, cache, args.dry_run, args.offline or bool(build.get("offline")),
                  args.download, args.no_cache)
    fp_ref = (spec.get("target") or {}).get("fingerprint")
    if fp_ref:
        ctx.fingerprint = load_yaml(contained_path(ctx.root, str(fp_ref), "fingerprint", must_exist=True))
    ctx.cpu = resolve_cpu(spec, ctx.fingerprint)
    return ctx


def acquire_kernel(ctx: Context) -> dict:
    kernel = ctx.spec.get("kernel") or {}
    version = str(kernel.get("version") or "")
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
        raise GenKernelError("E101: kernel.version must be pinned (for example 6.18.68); unpinned moving heads are not reproducible")
    major = version.split(".")[0]
    mirror = str(((kernel.get("source") or {}).get("mirror")) or KERNEL_MIRROR).rstrip("/")
    url = f"{mirror}/v{major}.x/linux-{version}.tar.xz"
    sig_url = f"{mirror}/v{major}.x/linux-{version}.tar.sign"
    dl = ctx.cache / "downloads"
    src_parent = ctx.cache / "sources"
    tarball = dl / f"linux-{version}.tar.xz"
    signature = dl / f"linux-{version}.tar.xz.sign"
    src = src_parent / f"linux-{version}"
    expected = (kernel.get("source") or {}).get("sha256")
    if not tarball.is_file():
        if ctx.dry_run:
            print(f"  [dry-run] would download {url}")
            return {"version": version, "source_dir": str(src), "tarball": str(tarball), "sha256": expected or "pending"}
        if ctx.offline or not ctx.download:
            raise GenKernelError(f"E102: kernel tarball missing; rerun with --download: {tarball}", EXIT_ACQUIRE)
        dl.mkdir(parents=True, exist_ok=True)
        print(f"  GET {url}")
        urllib.request.urlretrieve(url, tarball)
    if ctx.dry_run:
        return {"version": version, "source_dir": str(src), "tarball": str(tarball), "sha256": expected or "pending"}
    actual = sha256_file(tarball)
    if expected and actual.lower() != str(expected).lower():
        raise GenKernelError(f"E103: kernel SHA-256 mismatch: expected {expected}, got {actual}", EXIT_ACQUIRE)
    trust = ((ctx.spec.get("acquisition") or {}).get("trust") or {})
    signers = [str(x).replace(" ", "").upper() for x in trust.get("kernel_signers", [])]
    require_sig = bool(trust.get("require_pgp", True))
    signer = None
    if require_sig:
        if not signers or any(not re.fullmatch(r"[0-9A-F]{40}|[0-9A-F]{64}", item) for item in signers):
            raise GenKernelError("E104: acquisition.trust.kernel_signers must contain full 40- or 64-hex PGP fingerprints when require_pgp is true", EXIT_ACQUIRE)
        if not signature.is_file():
            if ctx.offline or not ctx.download:
                raise GenKernelError(f"E105: signature missing; rerun with --download: {signature}", EXIT_ACQUIRE)
            print(f"  GET {sig_url}")
            urllib.request.urlretrieve(sig_url, signature)
        gpg = tool(ctx, "gpg", "gpg")
        xz = tool(ctx, "xz", "xz")
        # Linux kernel .tar.sign signs the uncompressed tar stream.
        p1 = subprocess.Popen([xz, "-dc", str(tarball)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p2 = subprocess.run([gpg, "--batch", "--status-fd=1", "--verify", str(signature), "-"],
                            stdin=p1.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p1.stdout.close()
        xz_err = p1.stderr.read() if p1.stderr else b""
        xz_rc = p1.wait()
        if p2.returncode or xz_rc:
            raise GenKernelError("E106: kernel PGP signature or xz stream verification failed: " +
                                 p2.stderr.decode(errors="replace") + xz_err.decode(errors="replace"), EXIT_ACQUIRE)
        statuses = p2.stdout.decode(errors="replace")
        match = re.search(r"\[GNUPG:\] VALIDSIG ([0-9A-Fa-f]+)", statuses)
        signer = match.group(1).upper() if match else None
        if not signer or not any(signer == allowed or signer.endswith(allowed) for allowed in signers):
            raise GenKernelError(f"E107: kernel signer {signer or 'unknown'} is not explicitly trusted", EXIT_ACQUIRE)
    stamp = src / ".gen_kernel_source.json"
    if ctx.no_cache and src.exists():
        shutil.rmtree(src)
    if src.is_dir() and stamp.is_file():
        try:
            old = json.loads(stamp.read_text())
        except Exception:
            old = {}
        if old.get("tarball_sha256") != actual:
            shutil.rmtree(src)
    if not src.is_dir():
        src_parent.mkdir(parents=True, exist_ok=True)
        # Reject absolute paths, parent traversal, links escaping extraction root.
        with tarfile.open(tarball, "r:xz") as tf:
            root = src_parent.resolve()
            members = tf.getmembers()
            for member in members:
                target = (root / member.name).resolve()
                if not target.is_relative_to(root):
                    raise GenKernelError(f"E108: unsafe path in kernel archive: {member.name}", EXIT_ACQUIRE)
                if member.isdev() or member.isfifo():
                    raise GenKernelError(f"E109: special file rejected in kernel archive: {member.name}", EXIT_ACQUIRE)
                if member.issym() or member.islnk():
                    link_target = (target.parent / member.linkname).resolve()
                    if not link_target.is_relative_to(root):
                        raise GenKernelError(f"E110: unsafe link in kernel archive: {member.name}", EXIT_ACQUIRE)
                    if not hasattr(tarfile, "data_filter"):
                        raise GenKernelError("E111: safe symlink extraction requires Python 3.12+; upgrade Python or use a verified pre-extracted source tree", EXIT_ACQUIRE)
            if hasattr(tarfile, "data_filter"):
                tf.extractall(src_parent, members=members, filter="data")
            else:
                # Python 3.10/3.11: prior validation rejects traversal and special files.
                tf.extractall(src_parent, members=members)
        if not src.is_dir():
            raise GenKernelError(f"E110: archive did not contain expected directory {src}", EXIT_ACQUIRE)
        write_json(stamp, {"version": version, "tarball_sha256": actual, "signer": signer})
    return {"version": version, "source_dir": str(src), "tarball": str(tarball),
            "sha256": actual, "signer": signer, "source_url": url}


def kconfig_symbol(name: str) -> str:
    return str(name).removeprefix("CONFIG_")


def configure_kernel(ctx: Context, acquired: dict) -> dict:
    src = Path(acquired["source_dir"])
    out = ctx.work / "kernel-build"
    out.mkdir(parents=True, exist_ok=True)
    arch = ctx.cpu["arch"]
    make_arch = ARCHES[arch]["make_arch"]
    env = {"ARCH": make_arch, "KBUILD_OUTPUT": str(out)}
    cfg = ((ctx.spec.get("kernel") or {}).get("config") or {})
    base = str(cfg.get("base") or ARCHES[arch]["defconfig"])
    if base.startswith("file:"):
        config_src = contained_path(ctx.root, base[5:], "kernel config", must_exist=True)
        shutil.copyfile(config_src, out / ".config")
    else:
        command(ctx, [tool(ctx, "make", "make"), "-C", src, f"O={out}", f"ARCH={make_arch}", base], env=env)
    fragments = []
    for item in cfg.get("fragments", []):
        frag = contained_path(ctx.root, str(item), "Kconfig fragment", must_exist=True)
        fragments.append(str(frag))
    if fragments:
        merge = src / "scripts/kconfig/merge_config.sh"
        command(ctx, ["sh", merge, "-m", "-O", out, out / ".config", *fragments], env=env)
    symbols = cfg.get("symbols") or {}
    config_tool = src / "scripts/config"
    for flag, values in (("-e", symbols.get("enable", [])),
                         ("-d", symbols.get("disable", [])),
                         ("-m", symbols.get("module", []))):
        for value in values:
            command(ctx, [config_tool, "--file", out / ".config", flag, kconfig_symbol(value)])
    for key, value in (symbols.get("set") or {}).items():
        # Use typed Kconfig setters: bool/tristate, integer, hex, string.
        key = kconfig_symbol(key)
        if isinstance(value, bool):
            flag, val = ("-e", key) if value else ("-d", key)
            command(ctx, [config_tool, "--file", out / ".config", flag, key])
        elif isinstance(value, int):
            command(ctx, [config_tool, "--file", out / ".config", "--set-val", key, str(value)])
        elif isinstance(value, str) and value.lower() in ("y", "m", "n"):
            flag = {"y": "-e", "m": "-m", "n": "-d"}[value.lower()]
            command(ctx, [config_tool, "--file", out / ".config", flag, key])
        else:
            command(ctx, [config_tool, "--file", out / ".config", "--set-str", key, str(value)])
    if ctx.cpu.get("kconfig"):
        command(ctx, [config_tool, "--file", out / ".config", "-e", ctx.cpu["kconfig"]])
    command(ctx, [tool(ctx, "make", "make"), "-C", src, f"O={out}", f"ARCH={make_arch}", "olddefconfig"], env=env)
    validate_kconfig(ctx, src, out, cfg.get("validate") or {}, make_arch)
    config_hash = sha256_file(out / ".config") if (out / ".config").is_file() else "dry-run"
    return {"source_dir": str(src), "out": str(out), "version": acquired["version"],
            "config_hash": config_hash, "make_arch": make_arch}


def validate_kconfig(ctx: Context, src: Path, out: Path, rules: dict, make_arch: str) -> None:
    config_file = out / ".config"
    if ctx.dry_run or not config_file.is_file():
        return
    try:
        from kconfiglib import Kconfig
        old_arch, old_srcarch = os.environ.get("ARCH"), os.environ.get("SRCARCH")
        os.environ["ARCH"], os.environ["SRCARCH"] = make_arch, make_arch
        try:
            kconf = Kconfig(str(src / "Kconfig"), warn=False)
        finally:
            if old_arch is None: os.environ.pop("ARCH", None)
            else: os.environ["ARCH"] = old_arch
            if old_srcarch is None: os.environ.pop("SRCARCH", None)
            else: os.environ["SRCARCH"] = old_srcarch
        kconf.load_config(str(config_file))
        symbols = kconf.syms
        for name in rules.get("require", []):
            sym = symbols.get(kconfig_symbol(name))
            if sym is None or sym.tri_value == 0:
                raise GenKernelError(f"E301: required Kconfig symbol not enabled: {name}")
        for name in rules.get("forbid", []):
            sym = symbols.get(kconfig_symbol(name))
            if sym is not None and sym.tri_value != 0:
                raise GenKernelError(f"E302: forbidden Kconfig symbol enabled: {name}")
    except ImportError:
        text = config_file.read_text(errors="replace")
        for name in rules.get("require", []):
            symbol = kconfig_symbol(name)
            if not re.search(rf"^CONFIG_{re.escape(symbol)}=(?:y|m)$", text, re.M):
                raise GenKernelError(f"E301: required Kconfig symbol not enabled: {name}")
        for name in rules.get("forbid", []):
            symbol = kconfig_symbol(name)
            if re.search(rf"^CONFIG_{re.escape(symbol)}=(?:y|m)$", text, re.M):
                raise GenKernelError(f"E302: forbidden Kconfig symbol enabled: {name}")


def compile_kernel(ctx: Context, configured: dict) -> dict:
    src, out = Path(configured["source_dir"]), Path(configured["out"])
    make_arch = configured["make_arch"]
    jobs = str((ctx.spec.get("build") or {}).get("jobs", "auto"))
    if jobs == "auto":
        jobs = str(os.cpu_count() or 2)
    if not jobs.isdigit() or int(jobs) < 1:
        raise GenKernelError("E401: build.jobs must be a positive integer or 'auto'")
    env = {"ARCH": make_arch}
    if ctx.cpu.get("kcflags"):
        env["KCFLAGS"] = ctx.cpu["kcflags"]
    make = tool(ctx, "make", "make")
    command(ctx, [make, "-C", src, f"O={out}", f"ARCH={make_arch}", f"-j{jobs}", "bzImage" if ctx.cpu["arch"] == "x86_64" else "Image", "modules"], env=env)
    image_rel = ARCHES[ctx.cpu["arch"]]["image"]
    image = out / image_rel
    if not ctx.dry_run and not image.is_file():
        raise GenKernelError(f"E402: kernel build completed but expected Linux image is missing: {image}", EXIT_BUILD)
    modules_root = ctx.work / "module-staging"
    command(ctx, [make, "-C", src, f"O={out}", f"ARCH={make_arch}",
                  f"INSTALL_MOD_PATH={modules_root}", "modules_install"], env=env)
    return {"kernel_image": str(image), "modules_root": str(modules_root),
            "system_map": str(out / "System.map"), "version": configured["version"],
            "config_hash": configured["config_hash"], "source_dir": str(src),
            "build_dir": str(out), "make_arch": make_arch}


def sign_modules(ctx: Context, built: dict) -> dict:
    signing = ((((ctx.spec.get("kernel") or {}).get("security") or {}).get("module_signing")) or {})
    if not signing.get("enabled", False):
        return {"signed_modules": 0, "module_signing": "disabled"}
    key_ref, cert_ref = signing.get("key_ref"), signing.get("cert_ref")
    if not key_ref or not cert_ref:
        raise GenKernelError("E410: module_signing.enabled requires key_ref and cert_ref")
    key = resolve_secret(ctx, key_ref)
    cert = resolve_secret(ctx, cert_ref)
    if not key or not cert or not Path(key).is_file() or not Path(cert).is_file():
        raise GenKernelError("E411: module signing key/certificate references must resolve to existing files")
    sign_file = Path(built["source_dir"]) / "scripts/sign-file"
    count = 0
    for module in Path(built["modules_root"]).rglob("*.ko"):
        command(ctx, [sign_file, str(signing.get("hash", "sha256")), key, cert, module])
        count += 1
    return {"signed_modules": count, "module_signing": "enabled"}


def resolve_secret(ctx: Context, ref: str) -> str | None:
    if ref.startswith("env:"):
        return os.environ.get(ref[4:])
    if ref.startswith("vault://"):
        vault_path = ((ctx.spec.get("security") or {}).get("vault_file"))
        if not vault_path:
            return None
        data = json.loads(contained_path(ctx.root, vault_path, "vault file", must_exist=True).read_text())
        cur: Any = data
        for part in ref[len("vault://"):].split("/"):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur if isinstance(cur, str) else None
    return None


def assemble_rootfs(ctx: Context, built: dict) -> dict:
    root = ctx.work / "rootfs"
    root.mkdir(parents=True, exist_ok=True)
    kernel = ctx.spec.get("kernel") or {}
    handoff = kernel.get("handoff") or {}
    # Explicitly copy an existing base rootfs; never invent a supervisor executable.
    root_source = (ctx.spec.get("image") or {}).get("rootfs_source")
    if root_source:
        source = contained_path(ctx.root, str(root_source), "image.rootfs_source", must_exist=True)
        if not source.is_dir():
            raise GenKernelError("E501: image.rootfs_source must be a directory")
        if not ctx.dry_run:
            shutil.copytree(source, root, dirs_exist_ok=True, symlinks=True)
    mod_src = Path(built["modules_root"]) / "lib/modules"
    if mod_src.is_dir() and not ctx.dry_run:
        shutil.copytree(mod_src, root / "lib/modules", dirs_exist_ok=True, symlinks=True)
    (root / "boot").mkdir(parents=True, exist_ok=True)
    if not ctx.dry_run:
        shutil.copy2(built["kernel_image"], root / "boot" / "vmlinuz")
    init_path = root / "sbin/init"
    if root_source and not init_path.exists():
        raise GenKernelError("E501: supplied rootfs is missing /sbin/init")
    if root_source and not (root / "bin/sh").exists() and not (root / "usr/bin/sh").exists():
        raise GenKernelError("E501: supplied rootfs is missing /bin/sh (or /usr/bin/sh)")
    supervisor = root / "opt/lowl/bin/lowl_supervisor"
    if (ctx.spec.get("runtimes") or {}).get("baremetal", {}).get("enabled"):
        if not supervisor.is_file() and not ctx.dry_run:
            raise GenKernelError("E502: baremetal lane selected but opt/lowl/bin/lowl_supervisor is missing")
    return {"rootfs": str(root), "kernel_in_rootfs": str(root / "boot/vmlinuz"),
            "modules_installed": mod_src.is_dir()}


def make_initramfs(ctx: Context, rootfs: Path, version: str) -> Path:
    output = ctx.work / f"initramfs-{version}.cpio.gz"
    if ctx.dry_run:
        print("  [dry-run] initramfs would be generated from", rootfs)
        return output
    cpio = tool(ctx, "cpio", "cpio")
    gzip = tool(ctx, "gzip", "gzip")
    # NUL-safe file list; paths are relative and sorted for deterministic order.
    files = sorted(p.relative_to(rootfs).as_posix() for p in rootfs.rglob("*"))
    listing = "".join(name + "\0" for name in files).encode()
    proc = subprocess.run([cpio, "--null", "-o", "-H", "newc", "--reproducible"],
                          cwd=rootfs, input=listing, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        raise GenKernelError("E503: cpio initramfs generation failed: " + proc.stderr.decode(errors="replace"), EXIT_BUILD)
    gz = subprocess.run([gzip, "-n", "-9"], input=proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if gz.returncode:
        raise GenKernelError("E504: gzip initramfs generation failed", EXIT_BUILD)
    output.write_bytes(gz.stdout)
    return output


def create_handoff(ctx: Context, built: dict, signing: dict, rootfs_info: dict) -> dict:
    handoff = (((ctx.spec.get("kernel") or {}).get("handoff")) or {})
    dest = contained_path(ctx.root, str(handoff.get("dir", "build/kernel-out")), "kernel.handoff.dir")
    if ctx.dry_run:
        print(f"  [dry-run] kernel handoff would be written to {dest}")
        return {"handoff_dir": str(dest), "manifest": str(dest / "kernel_manifest.json")}
    dest.mkdir(parents=True, exist_ok=True)
    kernel_name = f"vmlinuz-{built['version']}-lowl"
    shutil.copy2(built["kernel_image"], dest / kernel_name)
    shutil.copytree(built["modules_root"], dest / "modules", dirs_exist_ok=True, symlinks=True)
    for source, target in ((Path(built["build_dir"]) / ".config", "config.full"),
                           (Path(built["system_map"]), "System.map")):
        if source.is_file():
            shutil.copy2(source, dest / target)
    manifest = {
        "manifest_version": 2,
        "generator": {"name": "gen_kernel", "version": VERSION},
        "kernel": {"version": built["version"], "architecture": ctx.cpu["arch"],
                   "linux_arch": built["make_arch"], "path": kernel_name,
                   "sha256": sha256_file(dest / kernel_name)},
        "modules": {"path": "modules/", "signed_count": signing["signed_modules"]},
        "configuration": {"sha256": built["config_hash"], "file": "config.full"},
        "cpu": ctx.cpu,
        "source": ctx.lock,
        "rootfs": {"path": str(rootfs_info["rootfs"]), "kernel_installed": True},
        "artifacts": {}
    }
    for p in sorted(dest.rglob("*")):
        if p.is_file() and p.name != "kernel_manifest.json":
            manifest["artifacts"][p.relative_to(dest).as_posix()] = sha256_file(p)
    mpath = dest / str(handoff.get("manifest", "kernel_manifest.json"))
    write_json(mpath, manifest)
    return {"handoff_dir": str(dest), "manifest": str(mpath)}


def verify_manifest(directory: Path) -> bool:
    mpath = directory / "kernel_manifest.json"
    if not mpath.is_file():
        raise GenKernelError(f"E601: missing manifest: {mpath}")
    manifest = json.loads(mpath.read_text())
    bad = []
    for rel, expected in manifest.get("artifacts", {}).items():
        path = (directory / rel).resolve()
        if not path.is_relative_to(directory.resolve()) or not path.is_file():
            bad.append(f"missing/unsafe {rel}")
        elif sha256_file(path) != expected:
            bad.append(f"hash mismatch {rel}")
    kernel = manifest.get("kernel") or {}
    kpath = directory / str(kernel.get("path", ""))
    if not kpath.is_file() or sha256_file(kpath) != kernel.get("sha256"):
        bad.append("kernel image missing or hash mismatch")
    if bad:
        for item in bad:
            print("FAIL", item)
        return False
    print(f"OK: verified {len(manifest.get('artifacts', {}))} artifacts and Linux kernel {kernel.get('version')}")
    return True


def build_pipeline(ctx: Context, stop_after="handoff") -> dict:
    stages = {}
    print("\n=== S0 resolve ===")
    stages["resolved"] = {"spec_hash": sha256_json(ctx.spec), "cpu": ctx.cpu}
    write_json(ctx.work / "resolved.json", {"spec": ctx.spec, **stages["resolved"]})
    if stop_after == "resolve":
        return stages
    print("\n=== S1 acquire Linux kernel ===")
    acquired = acquire_kernel(ctx)
    ctx.lock = acquired
    stages["acquisition"] = acquired
    if stop_after == "fetch":
        return stages
    print("\n=== S2 configure Linux kernel ===")
    configured = configure_kernel(ctx, acquired)
    stages["configuration"] = configured
    if stop_after == "configure":
        return stages
    print("\n=== S3 compile Linux kernel and modules ===")
    built = compile_kernel(ctx, configured)
    stages["build"] = built
    if stop_after == "build":
        return stages
    print("\n=== S4 sign kernel modules ===")
    signing = sign_modules(ctx, built)
    stages["signing"] = signing
    print("\n=== S5/S6 runtime and component staging ===")
    # Components/runtimes are opt-in integrations. Their source artifacts are
    # not represented as built unless a corresponding external tool succeeds.
    rootfs_info = assemble_rootfs(ctx, built)
    print("\n=== S7 rootfs and kernel handoff ===")
    root_source = (ctx.spec.get("image") or {}).get("rootfs_source")
    initramfs = None
    if root_source:
        initramfs = make_initramfs(ctx, Path(rootfs_info["rootfs"]), built["version"])
    else:
        print("  rootfs_source not configured; kernel and modules are staged, but no bootable initramfs is claimed")
    handoff = create_handoff(ctx, built, signing, rootfs_info)
    stages["rootfs"] = rootfs_info
    stages["initramfs"] = str(initramfs) if initramfs else None
    stages["handoff"] = handoff
    write_json(ctx.work / "build_summary.json", stages)
    return stages


def doctor() -> int:
    print(f"gen_kernel {VERSION} — Python {sys.version.split()[0]}")
    print(f"PyYAML {yaml.__version__}")
    for name in ("make", "gcc", "g++", "bc", "bison", "flex", "openssl", "perl", "python3", "xz", "tar", "gpg", "cpio", "gzip"):
        found = shutil.which(name)
        print(f"{'OK  ' if found else 'MISS'} {name:12} {found or ''}")
    try:
        import kconfiglib  # noqa
        print("OK   kconfiglib")
    except ImportError:
        print("INFO kconfiglib not installed; .config text validation fallback enabled")
    return EXIT_OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="gen_kernel", description="YAML-driven Linux kernel and LOWL handoff builder")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check host build dependencies")
    for name, help_text in (("lint", "validate YAML and resolve CPU"),
                            ("resolve", "write normalized configuration"),
                            ("fetch", "acquire and authenticate pinned Linux source"),
                            ("configure", "configure Linux Kconfig"),
                            ("build", "compile Linux kernel, modules, and create handoff")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("definition")
        p.add_argument("--work")
        p.add_argument("--download", action="store_true", help="authorize network acquisition")
        p.add_argument("--offline", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--no-cache", action="store_true")
    p = sub.add_parser("manifest", help="verify every file recorded in a kernel handoff manifest")
    p.add_argument("directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            return doctor()
        if args.command == "manifest":
            return EXIT_OK if verify_manifest(Path(args.directory).resolve()) else EXIT_VALIDATION
        ctx = load_context(args)
        if args.command == "lint":
            print(f"lint OK: {ctx.spec['metadata']['name']} arch={ctx.cpu['arch']} march={ctx.cpu['march']}")
            return EXIT_OK
        ctx.work.mkdir(parents=True, exist_ok=True)
        if args.command == "resolve":
            write_json(ctx.work / "resolved.json", {"spec": ctx.spec, "cpu": ctx.cpu})
            print(ctx.work / "resolved.json")
            return EXIT_OK
        stop = {"fetch": "fetch", "configure": "configure", "build": "handoff"}[args.command]
        result = build_pipeline(ctx, stop)
        if args.command == "build":
            print("\nLinux kernel handoff:", result.get("handoff", {}).get("handoff_dir"))
            print("Manifest:", result.get("handoff", {}).get("manifest"))
        return EXIT_OK
    except GenKernelError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_USAGE
    except Exception as exc:
        print(f"E999: unexpected failure: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_BUILD


if __name__ == "__main__":
    raise SystemExit(main())
