Thank you — the repository scan is complete, and everything needed to define **gen_kernel** is now on the table. Below is the foundation document: what each repo contributes, the one architectural correction that makes the whole thing buildable, the full YAML schema, the complete build-process definition with live kernel download/verification, programmatic menuconfig control, and the JVM/MSIL/LLVM integration lanes. This is the specification `gen_kernel.py` will be written against in our next sessions.

---

# gen_kernel — Foundation Document v0.1

## 1. Repository Scan: What We Are Chaining

| Repository | Entry point | What it actually is | Role in the gen_kernel pipeline |
|---|---|---|---|
| **lowl** | `lowlc.py` (single-file Python, no deps) | LOWL systems language → x86-64 NASM assembly. `-f elf\|flat\|kernel\|coff\|boot`, `-O 0–3`, inline `asm()`, `#[interrupt]`/`#[kernel]`, `mmio_ptr<T>`, port I/O, MSR/CR access, ACPI/PCI/APIC helpers, SIMD vectors, 512-byte boot-sector target | **Lane C bare-metal compiler.** Builds bootloaders, freestanding kernel fragments, and the boot-sector demo. Also the reference semantics for the LOWL script language the System JIT executes |
| **gen_data_component** | `gen_data_component.py` | YAML → C++ component factory. Emits `.hpp/.cpp/_abi.cpp/describe.json/CMakeLists.txt`, cppux Plugin ABI 1, memory governor, hybrid sources (sql/file/abi/literal/env), transforms, `publish.abi.methods` + `file_output` | **The service/object layer.** Every OS service (vault, settings, driver-config store, script registry) is one of these components. gen_kernel invokes it per component definition |
| **gen_container** | `GenContainerWithTransform.hpp` (header-only, C++17/20, **GPL-3.0**) | Multi-index thread-aware record container: `key<I>()`, `hashSearch/hashSearchAll`, parallel `addBulk`/`parallelSort` (TBB), `Visitor`, `rangeQuery`, `DataTransformer` `{token}` templates, `BitPacker` | **The in-memory engine** under gen_webserver and the data services. Note: distinct from `gencontainer.hpp` (the storage facade inside gen_data_component). Two layers: GenContainerWithTransform = RAM engine; gencontainer.hpp = persistence facade (MapDB/UniversalDB/EntityEditor/WebTable) |
| **gen_desktop** | `gen-desktop` CLI (`src/cppux_build/…`, incl. `boot.py`, `osimage.py`) | cppux/v1 definitions + CXScript (AOT/VM/hybrid), native CPPUX CMake build, VM canvas plugin (46 ops), 11 device kinds, 7 architectures, 14 package formats, **and already an `image` stage that assembles kernel + initramfs + drivers + session + bootloader into ISO/USB** | **The downstream consumer.** gen_kernel does *not* duplicate image assembly — it produces signed kernel artifacts and hands them to `gen-desktop image`. The dependency contract (`--download` authorization, exit code 10, SHA-256 lockfile) is adopted verbatim by gen_kernel |
| **genetic_cipher** | `tools/gcgen.py` | YAML → compiled cipher components, C ABI v2, pools/pipelines/chains, `chacha_aead` as the only authenticated terminal, **sealed `.gcs` builds** (SHAKE256 pins, `GC_LIBRARY_KEY`, memfd loading), Python adapters, C++ `IExtension` hooks | **The security factory.** Builds the vault cipher component, seals sensitive service libraries, and seals the build manifest. Kernel module signing stays kernel-native (see §10) |

Two license notes worth recording now: GenContainerWithTransform is **GPL-3.0** while the rest are MIT — keep it in user-space services, never linked into anything you intend to ship under MIT-only terms. And gcgen's own manual is explicit: mixing transforms are *reversible processing, not encryption* — only `chacha_aead` authenticates. The schema below enforces that.

---

## 2. The One Architectural Correction: Where the JIT Actually Lives

Your PDFs describe a "System JIT with full hardware access" and a kernel that can be "built for Java bytecode or MSIL." Both ideas are realizable — but on Linux they map to specific rings, and getting this map right is what makes gen_kernel buildable instead of aspirational:

| Ring | What runs there | Your concept it implements |
|---|---|---|
| **Ring 0 (Linux kernel)** | Linux itself + **eBPF** (the only sanctioned in-kernel JIT: verified bytecode → native) + **sched_ext** (kernel ≥6.12: hot-swappable BPF CPU schedulers) | "Kernel JIT tailoring workers, threads, memory." sched_ext is *exactly* this: load a new scheduler at runtime, per workload, without reboot. DAMON handles memory-behavior tailoring the same way |
| **Ring 3, privileged supervisor** | LOWL **System JIT** process: DRM/KMS master, compositor, namespace/capability manager, integrity verifier | Your dual-tier Tier 1. It has `CAP_SYS_ADMIN` etc., not ring 0 — which is precisely how your LOWL Platform document already describes it ("runs directly on the Linux kernel") |
| **Ring 3, sandboxed** | **Application JIT** (seccomp-bpf + Landlock + fuel limits), JVM service, CoreCLR service, gen_webserver workers | Tier 2, per-connection sandboxes, managed runtimes |
| **Bare metal (no Linux)** | Lane B/C unikernels: **OSv** (JVM *is* the kernel), **Cosmos** (C# → IL2CPU → x86 kernel), **lowlc `-f kernel/boot`** | "A kernel built for just the Java bytecode / MSIL / LOWL" — literally true in this lane |

**Polyglot object binding** (your "polymorphic object binding capability") already has its lingua franca in your own code: every layer speaks a **C ABI** — cppux Plugin ABI 1, gcgen C ABI v2, JNI, P/Invoke, and the Box type. gen_kernel standardizes on: *unmangled name + version tuple + C-ABI marshalling* (your OOXF concept), with Box as the value envelope. JVM reaches kernel-adjacent objects through the `lowl_jni` bridge from your Java Kernel document; .NET through P/Invoke into the same symbols; LLVM/AIR through MCJIT. One object bus, four front doors.

---

## 3. The Label System

One YAML produces many OSes because **profiles are selected by labels, not by copy-paste**. Labels describe the machine and the intent; profiles are reusable fragments that attach where labels match.

```
Label taxonomy (genkernel/v1)
  arch/        x86_64 | aarch64 | riscv64
  vendor/      intel | amd | qualcomm | nvidia
  role/        desktop | gaming | kiosk | server | embedded | medical | industrial
  form/        laptop | workstation | handheld | sbc | rack
  security/    standard | high | cnsa
  runtime/     native | jvm | dotnet | llvm | baremetal
```

```yaml
# profiles/gaming.yaml — a reusable KernelProfile
apiVersion: genkernel/v1
kind: kernel_profile
metadata:
  name: gaming
selector:
  matchLabels: { role: gaming }
overlay:
  kernel:
    scheduling: { scheduler: scx_lavd }        # latency-aware BPF scheduler
    config:
      symbols:
        enable: [CONFIG_PREEMPT, CONFIG_HZ_1000, CONFIG_INTEL_HFI_THERMAL]
    drivers:
      gpu: { nvidia: nvidia_open }             # GSP open modules, Turing+
  runtimes:
    ebpf: { programs: [sched_ext, net_qos] }
```

Resolution order: **base definition → matching profiles (sorted by specificity) → hardware fingerprint → CLI overrides**. The merged result is hashed; that hash is the build identity.

---

## 4. The gen_kernel YAML Schema (v1, annotated)

```yaml
# os.yaml — one definition, one machine, one complete OS
apiVersion: genkernel/v1
kind: operating_system

metadata:
  name: lowl-workstation
  version: 1.0.0
  description: Intel workstation, LOWL supervisor, JVM + native runtimes
  labels:
    arch: x86_64
    vendor: intel
    role: desktop
    form: workstation
    security: high
    runtime: native

profiles:                          # explicit imports; selector profiles auto-attach
  - profiles/base-lowl.yaml
  - profiles/gaming.yaml           # attaches only if labels match

# ── Hardware ────────────────────────────────────────────────────────────
target:
  arch: x86_64
  form_factor: workstation
  fingerprint: fingerprints/t480.yaml   # from the hardware-detection utility
                                        # (your Software Printing doc, Part Two)

# ── The Linux kernel ────────────────────────────────────────────────────
kernel:
  channel: longterm                # mainline | stable | longterm — resolved live
                                   # against https://www.kernel.org/releases.json
  version: "6.18.68"               # optional pin; omit to track channel head
  reject_eol: true                 # 5.15/5.10 are EOL as of 2026-12 → hard error

  source:
    method: tarball                # tarball | git
    mirror: https://cdn.kernel.org/pub/linux/kernel
    verify:
      pgp: wkd                     # gpg --locate-keys torvalds@kernel.org gregkh@kernel.org
      allowed_signers:
        - "647F28654894E3BD457199BE38DBBDC86092693E"   # Greg KH
        - "ABAF11C65A2970B130ABE3C479BE3E4300411886"   # Linus
        - "E27E5D8A3403A2EF66873BBCDEA66FF797772CDC"   # Sasha Levin
      sha256: auto                 # cross-check sha256sums.asc (mirror integrity)
    patches: []                    # ordered, each {path, sha256}

  toolchain:
    cc: gcc                        # gcc | clang
    version_min: "12"
    lto: none                      # none | thin (clang only)
    rust: false
    ccache: true

  config:
    base: x86_64_defconfig         # defconfig | tinyconfig | file:path | profile:name
    strategy: fragments+symbols    # see §7 — merge_config.sh + scripts/config + olddefconfig
    fragments:
      - kconfig/core-lowl.config       # DRM/KMS, evdev, ALSA, namespaces, seccomp, Landlock
      - kconfig/gpu-intel.config       # i915 + xe
      - kconfig/ebpf-schedext.config   # BPF_SYSCALL, BPF_JIT, DEBUG_INFO_BTF, SCHED_CLASS_EXT
      - kconfig/security-high.config   # module sig force, IMA/EVM, lockdown
    symbols:
      enable:  [CONFIG_DRM_ACCEL, CONFIG_DRM_ACCEL_IVPU, CONFIG_CXL_BUS, CONFIG_CXL_MEM,
                CONFIG_MEMORY_HOTPLUG, CONFIG_DAMON, CONFIG_DAMON_RECLAIM,
                CONFIG_ZSWAP, CONFIG_ZRAM, CONFIG_IKCONFIG_PROC]
      disable: [CONFIG_DEBUG_INFO_NONE]
      module:  [CONFIG_SND_HDA_INTEL]
      set:
        CONFIG_LOCALVERSION: '"-lowl"'
        CONFIG_CMDLINE: '"quiet loglevel=3"'
    interactive: false             # true → passthrough to `make menuconfig` (§7.5)
    validate:                      # gate BEFORE compilation; failure = exit 1
      require: [CONFIG_DRM, CONFIG_BPF_SYSCALL, CONFIG_SECURITY_LANDLOCK,
                CONFIG_SCHED_CLASS_EXT, CONFIG_MODULE_SIG_FORCE]
      forbid:  [CONFIG_DEVKMEM, CONFIG_PROC_KCORE]

  drivers:
    gpu:
      intel: xe                    # i915 (legacy) | xe (Battlemage+) | builtin
      amd: amdgpu
      nvidia: nvk                  # nvk (nouveau+Mesa NVK) | nvidia_open | proprietary_dkms
    accel:                         # the AI-chipset lane (drivers/accel subsystem)
      intel_npu: ivpu
      amd_npu: amdxdna             # Ryzen AI
      qualcomm: fastrpc            # Hexagon DSP offload
    whitelist:
      enforce: true
      registry: gen_container://system/driver_whitelist   # hash+version table (§9)

  scheduling:
    governor: sched_ext
    scheduler: scx_rusty           # scx_lavd for gaming profile; ee vdf fallback
    fallback: eevdf
    epp: balance_performance       # intel_pstate/amd_pstate energy hint

  memory:
    hugepages_2mb: 512
    zswap: { enabled: true, compressor: zstd }
    damon_reclaim: { enabled: true, min_age_us: 120000000 }
    hotplug: true                  # dynamic memory add (your "elegantly adding memory")
    cxl: true                      # CXL memory expansion on modern boards

  security:
    lockdown: integrity            # none | integrity | confidentiality
    module_signing:
      enforce: true
      key_type: ecdsa_p384         # kernel-native sign-file; aligns with your CNSA work
      key_ref: vault://keys/kernel-module      # resolved from the vault component
    ima_evm: true
    secure_boot: { uki: true }     # Unified Kernel Image, signed
    manifest_cipher:               # genetic_cipher seals the BUILD MANIFEST only
      component: genetic_cipher/build_manifest.yaml
      terminal: chacha_aead        # schema rejects pipelines without it

# ── Execution tiers ─────────────────────────────────────────────────────
runtimes:
  system_jit:                      # Tier 1: privileged user-space supervisor
    engine: lowl_air
    supervisor: true
    capabilities: [CAP_SYS_ADMIN, CAP_NET_ADMIN, CAP_SYS_NICE]
    sources: scripts/system/*.lowl

  application_jit:                 # Tier 2: sandboxed
    engine: lowl_air
    sandbox: { seccomp: profiles/app.bpf, landlock: [/usr, /home, /var/lib/lowl],
               fuel: 300000 }

  ebpf:                            # the real in-kernel JIT lane
    enabled: true
    programs: [sched_ext, oom_policy, net_qos]
    toolchain: clang-bpf

  jvm:
    enabled: true
    distribution: temurin
    version: "21"
    mode: system_service           # ring-3 service; JNI bridge below
    jni_bridge: java-kernel/lowl_jni   # your Java Kernel doc, built at stage S5
    headless: true

  dotnet:
    enabled: false
    version: "10"
    mode: nativeaot                # nativeaot (static, appliances) | coreclr (dynamic)

  llvm:
    mcjit: true                    # AIR/bitcode execution in user space

  baremetal:                       # Lane B/C — mutually exclusive with kernel: above
    enabled: false
    lane: lowl                     # lowl (lowlc -f kernel|boot) | osv_jvm | cosmos_msil

# ── Components & services (your existing factories) ─────────────────────
components:                        # each built by gen_data_component.py
  - definition: components/vault.yaml         # personal vault: financial/crypto keys
    seal_with: genetic_cipher/vault_cipher.yaml   # gcgen sealed .gcs output
  - definition: components/settings_store.yaml    # driver+application state, history
  - definition: components/driver_whitelist.yaml
  - definition: components/script_registry.yaml   # gen_webserver script source

services:
  gen_container:
    engine: GenContainerWithTransform          # RAM engine (GPL — user-space only)
    facade: gencontainer.hpp                   # persistence facade
    store: { driver: mapdb, path: /var/lib/lowl/system.db }
    memory: { budget_bytes: 268435456, eviction: lru, on_overflow: spill }

  gen_webserver:
    listeners:
      - { protocol: http,  port: 8080 }
      - { protocol: h2,    port: 8443, tls: vault://certs/server }
      - { protocol: ws,    port: 8081 }
      - { protocol: srsp,  port: 9443, ring: cluster.yaml }   # your ring protocol
    script_source:
      registry: gen_container://system/script_registry       # DB-backed, per your doc
      require: { sha256: true, signature: true }             # unregistered script → deny
    jit:
      core: { mode: aot }              # hot routes compiled native
      periphery: { mode: vm, fuel: 300000 }
    sandbox_per_connection: true       # §9
    transforms: DataTransformer        # {token} templating from GenContainer
    assets: { codec: organic, progressive: true }

# ── Desktop handoff ─────────────────────────────────────────────────────
desktop:
  tool: gen_desktop
  definition: desktops/workstation.yaml    # cppux/v1 document
  script_mode: hybrid
  cppux_source: ../cppux-native
  handoff: build/kernel_artifact.json      # contract consumed by gen-desktop image

# ── Image, build policy, delivery ───────────────────────────────────────
image:
  initramfs: custom                  # custom (LOWL init) | dracut
  bootloader: uki                    # uki | grub
  media: iso                         # iso | usb
  assemble_via: gen_desktop          # gen-desktop image --kernel-manifest …

build:
  jobs: auto
  cache: ~/.cache/gen_kernel/cas     # content-addressed; Gentoo speed, binary reuse
  download: false                    # gen-desktop contract: explicit authorization
  offline: false
  reproducible: true                 # savedefconfig + toolchain hash + source hash

delivery:
  sign: true
  delta: true                        # binary-diff updates (Software Printing doc)
  channel: stable
```

**Companion fingerprint document** (produced by the detection utility):

```yaml
apiVersion: genkernel/v1
kind: hardware_fingerprint
metadata: { name: t480, hash: "sha256:…" }
cpu:   { vendor: intel, model: i7-12700K, cores: 12, threads: 20,
         features: [sse4.2, avx2], hfi: true }
gpu:   [ { vendor: intel, driver: xe }, { vendor: nvidia, model: rtx3070 } ]
accel: [ { kind: npu, driver: ivpu } ]
memory: { total_gb: 32, cxl: false }
storage: [ { bus: nvme, model: 980pro, tb: 1 } ]
display: { edid_sha256: "…", native: 2560x1440, hz: 144 }
```

---

## 5. The Kernel Build Process — Full Stage Definition

```
S0 resolve ─▶ S1 fetch ─▶ S2 configure ─▶ S3 build ─▶ S4 sign ─▶ S5 runtimes
                                                        │
S10 deliver ◀─ S9 image ◀─ S8 desktop ◀─ S7 rootfs ◀─ S6 components/services
```

| Stage | Action | Inputs → Outputs | Cache key |
|---|---|---|---|
| **S0 resolve** | Merge base + label-matched profiles + fingerprint; validate schema; emit merged spec | os.yaml → `resolved.json` | spec hash |
| **S1 fetch** | Resolve channel via releases.json; download tarball + `.tar.sign`; WKD key import; PGP verify; sha256 cross-check; unpack into CAS | channel/pin → verified `linux-6.18.68/` | (version, sha256) |
| **S2 configure** | Base defconfig → fragment merge → symbol edits → `olddefconfig` → validation gate → `savedefconfig` | resolved.kernel.config → `.config`, `defconfig`, `config.hash` | (source hash, config hash, arch) |
| **S3 build** | `make -j$(nproc)` bzImage + modules; optional ccache; `make modules_install INSTALL_MOD_PATH=staging` | .config → `vmlinuz`, `modules/` | (config hash, toolchain hash, source hash) |
| **S4 sign** | `scripts/sign-file` per module (ECDSA P-384 key from vault); UKI assembly + Secure Boot sign; gcgen-sealed `kernel_artifact.json` | vmlinuz+modules → signed artifacts + manifest | never cached (key-bound) |
| **S5 runtimes** | Stage JVM/CoreCLR/NativeAOT payloads; build `lowl_jni` JNI bridge; compile eBPF programs (clang `-target bpf`); build scx scheduler; emit LOWL supervisor (lowlc/AIR) | runtimes block → rootfs fragments + BPF objects | per-runtime hashes |
| **S6 components/services** | `gen_data_component.py --build` per component; `gcgen.py --build` for vault cipher (sealed); instantiate MapDB stores; load script registry | components/services → `.so` plugins + `describe.json` + stores | definition hash + ABI version |
| **S7 rootfs/initramfs** | Assemble minimal rootfs; LOWL init (or dracut); embed driver whitelist + integrity DB | S3–S6 outputs → `rootfs/`, `initramfs.img` | composite hash |
| **S8 desktop** | `gen-desktop build --input desktops/… --cppux-source … --script-mode hybrid` | cppux/v1 def → native desktop app + plugins | gen-desktop lockfile |
| **S9 image** | `gen-desktop image … --kernel-manifest build/kernel_artifact.json` → ISO/USB | everything → bootable image | composite hash |
| **S10 deliver** | Sign image, compute delta vs. previous channel head, publish | image → signed artifact + `.delta` | — |

**Handoff contract** (`kernel_artifact.json`) — the seam between gen_kernel and gen_desktop's existing `osimage.py`/`boot.py`:

```json
{ "abi": 1, "kernel": { "path": "cas/…/vmlinuz", "sha256": "…", "version": "6.18.68-lowl",
    "cmdline": "quiet loglevel=3", "modules_dir": "cas/…/modules", "signed": true },
  "initramfs": { "path": "…", "sha256": "…" },
  "secure_boot": { "uki": "…", "cert": "…" },
  "manifest_signature": "genetic_cipher sealed, chacha_aead" }
```

Two wiring options: **(a)** gen_kernel wraps `gen-desktop image` and passes the manifest (preferred, zero duplication); **(b)** a small patch to `osimage.py` adding `--kernel-manifest` so its internal kernel stage is skipped when external artifacts are supplied. We implement (a) first.

**Orchestrator skeleton** (the program we write next — stage contracts fixed now):

```python
# gen_kernel.py — stage DAG runner, gen-desktop dependency contract adopted
STAGES = ["resolve","fetch","configure","build","sign","runtimes",
          "components","rootfs","desktop","image","deliver"]

class Stage:
    name: str
    def cache_key(self, ctx) -> str: ...
    def run(self, ctx, inputs) -> dict: ...     # returns artifact record

def main():
    spec = load_and_merge(args.definition, args.profile, args.fingerprint)  # S0
    ctx  = Context(spec, cas=Cache("~/.cache/gen_kernel/cas"),
                   download=args.download)      # exit 10 if missing & unauthorized
    ledger = GenContainerLedger("build/ledger.db")   # every artifact: hash, stage, time
    for stage in DAG(spec):
        key = stage.cache_key(ctx)
        if cas.has(key) and stage.name != "sign":
            artifacts = cas.get(key)
        else:
            artifacts = stage.run(ctx, inputs_for(stage))
            cas.put(key, artifacts)
        ledger.record(stage.name, key, artifacts)
    emit_manifest(ledger, seal="genetic_cipher/build_manifest.yaml")
```

CLI mirrors your other tools: `gen_kernel doctor | resolve | fetch | configure | build --stage S | chain | kconfig --menu`. Exit codes reuse gen-desktop's convention (**10 = missing dependency**, 1 = validation, 4 = compile/link).

---

## 6. Kernel Source Download — Live, Verified, Current

The fetch stage resolves against `https://www.kernel.org/releases.json`. As of **today (2026-12-18)** it reports:

| Channel | Version | Released | Notes |
|---|---|---|---|
| mainline | 7.4-rc7 | 2026-12-13 | release candidate — never a default |
| stable | 7.3.9 | 2026-12-14 | `latest_stable` |
| **longterm** | **6.18.68** | 2026-12-14 | **recommended default** (newest LTS, sched_ext mature) |
| longterm | 6.12.122 | 2026-12-14 | conservative fallback (first sched_ext LTS) |
| longterm | 6.6.165 / 6.1.195 | 2026-12-14 | older fleets |
| longterm | 5.15.227 / 5.10.276 | 2026-12-01 | **EOL (`iseol: true`) → schema rejects** |

Concrete acquisition (exactly what S1 executes):

```bash
# 1. Resolve channel head (Python: json.load(urlopen(...)) → pick longterm, not iseol)
# 2. Import signer keys via kernel.org Web Key Directory (TLS-verified TOFU)
gpg2 --locate-keys torvalds@kernel.org gregkh@kernel.org

# 3. Download tarball + detached signature
curl -OL https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.18.68.tar.xz
curl -OL https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.18.68.tar.sign

# 4. Verify — signature is against the UNCOMPRESSED tar
xz -cd linux-6.18.68.tar.xz | gpg2 --verify linux-6.18.68.tar.sign -
#    → "Good signature from Greg Kroah-Hartman", fingerprint 647F…693E

# 5. Unpack into the CAS
tar xf linux-6.18.68.tar.xz -C ~/.cache/gen_kernel/cas/src/
```

Alternatives S1 supports: **git** (`git clone --depth 1 --branch v6.18.68 git://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git` — tag verification via `git tag -v`), kernel.org's own **`get-verified-tarball`** helper script, and **`sha256sums.asc`** for fast mirror-integrity checks (explicitly *not* a replacement for developer PGP). Every fetched object lands in the CAS keyed by sha256 — your Gentoo observation generalizes: source-built speed comes from the config, and the CAS means you compile each unique (source, config, toolchain) triple exactly once, ever.

---

## 7. menuconfig Under Programmatic Control

This is the answer to "countless hours of editing files." Kconfig is a constraint system; gen_kernel treats it as an **object model**, never as text to hand-edit.

**7.1 The mechanism stack** (what S2 runs, in order):

```bash
make O=out x86_64_defconfig                                  # base
scripts/kconfig/merge_config.sh -m -O out out/.config \
    kconfig/core-lowl.config kconfig/gpu-intel.config \
    kconfig/ebpf-schedext.config kconfig/security-high.config  # fragments
scripts/config --file out/.config \
    -e DRM_ACCEL -e DRM_ACCEL_IVPU -e CXL_BUS -e MEMORY_HOTPLUG \
    -e DAMON -e DAMON_RECLAIM -e ZSWAP -e ZRAM \
    -m SND_HDA_INTEL -d DEBUG_INFO_NONE \
    --set-str LOCALVERSION "-lowl" --set-str CMDLINE "quiet loglevel=3"
make O=out olddefconfig                                      # dependency closure
make O=out savedefconfig                                     # minimal reproducible artifact
```

**7.2 YAML → command mapping:**

| YAML | Operation |
|---|---|
| `config.base` | `make <base>` |
| `config.fragments[]` | `merge_config.sh -m` (later fragments win) |
| `symbols.enable / disable / module` | `scripts/config -e / -d / -m` |
| `symbols.set` | `--set-str` / `--set-val` |
| (always) | `make olddefconfig` — resolves dependencies, silently selects prerequisites |
| `config.validate` | gate below; **failure aborts before any compilation** |

**7.3 kconfiglib — the object-oriented layer.** `pip install kconfiglib` gives a Python API over the same Kconfig grammar the kernel uses. This is where validation and dependency-aware editing live:

```python
from kconfiglib import Kconfig, TRI
kconf = Kconfig("Kconfig", srctree=src, env={"ARCH": "x86_64", "SRCARCH": "x86"})
kconf.load_config("out/.config")
for name in spec.require:
    sym = kconf.symbols[name]
    if sym.tri_value == 0:
        raise ValidationError(f"{name} unmet; deps: {sym.direct_dep}")  # explains WHY
for name in spec.forbid:
    kconf.symbols[name].set_value(0)
kconf.write_config("out/.config")          # full closure, equivalent to olddefconfig
kconf.write_min_config("out/defconfig")    # savedefconfig equivalent
```

Because kconfiglib exposes `direct_dep` and visibility, error messages become *"CONFIG_SCHED_CLASS_EXT requires BPF_SYSCALL and DEBUG_INFO_BTF"* instead of a silent no-op — your typed-failure design rule, applied to the kernel.

**7.4 Reproducibility:** the `defconfig` + fragment set + toolchain version are hashed into the S3 cache key and recorded in the sealed manifest. Two machines with the same fingerprint get bit-identical configs — the aviation-grade determinism your Software Printing document requires.

**7.5 Interactive escape hatch:** `interactive: true` (or `gen_kernel kconfig os.yaml --menu`) runs the real `make menuconfig`/`nconfig` TUI on the merged `.config`, then re-runs validation and `savedefconfig` on exit. Human edits are captured back into a fragment file — so even manual tuning becomes declarative and reproducible.

---

## 8. JVM, MSIL, and LLVM as Kernel-Functional Pieces

**Lane A — managed runtimes as system services (default, production):**

| Runtime | Ring-0 on Linux? | gen_kernel integration | Kernel symbols needed |
|---|---|---|---|
| **JVM** | No — and nothing legitimate does this on Linux | Temurin 21 staged at S5 as an early supervisor service; **`lowl_jni`** (your Java Kernel doc) built against the running kernel's userspace headers; Java gets System, DesktopManager, DOM, Input, Font objects via JNI exactly as your doc specifies | Standard (futex, memfd, epoll); `CONFIG_IKCONFIG_PROC` for introspection |
| **MSIL/.NET** | No | Two modes: **NativeAOT** (`dotnet publish /p:PublishAot=true`) → self-contained native binaries, ideal for kiosks/appliances; **CoreCLR** service where dynamic loading/`Reflection.Emit` is needed; P/Invoke into the same C-ABI object bus | Standard |
| **LLVM** | Only via BPF backend | MCJIT/`lli` for AIR + bitcode in user space; `clang -target bpf` for the in-kernel lane | `CONFIG_BPF_SYSCALL`, `CONFIG_BPF_JIT` |
| **eBPF + sched_ext** | **Yes — verified JIT** | The genuine "kernel JIT." S5 compiles scheduler/oom/net programs; supervisor hot-loads them per workload. `scx_lavd` for gaming latency, `scx_rusty` for mixed desktop, `scx_layered` for server fleets | `CONFIG_SCHED_CLASS_EXT`, `CONFIG_DEBUG_INFO_BTF`, `CONFIG_BPF_JIT` (all in `ebpf-schedext.config`) |

This is precisely your "tailor running systems of worker and thread and memory management": sched_ext swaps the CPU scheduler *live*; DAMON-reclaim tunes memory behavior *live*; both are JIT-compiled, verified, and revocable — the safety property a ring-0 JVM could never give you.

**Lane B/C — managed code as the actual kernel (appliance/research):**

| Lane | Toolchain | What it literally is |
|---|---|---|
| `osv_jvm` | OSv + capstan | Unikernel where the JVM runs in kernel address space; one Java application per image. Your "kernel built for Java bytecode" — real and proven |
| `cosmos_msil` | Cosmos UserKit + IL2CPU | C# → MSIL → IL2CPU → x86 native kernel; plugs for hardware. Your "MSIL kernel" — real and active |
| `lowl` | `lowlc.py -f kernel` / `-f boot` | Your own language, your own bare metal; `tools/build_boot_image.py` already produces bootable images without NASM |

The schema makes `runtimes.baremetal` mutually exclusive with the `kernel:` block — one image, one lane, no ambiguity. Lane A ships first; B/C are declared, buildable escape routes for the embedded product types in your catalog.

---

## 9. gen_webserver and the Data Service Flow

The webserver is not a separate product — it is the composition you already own:

```
request ─▶ listener (http/h2/ws/srsp)
        ─▶ per-connection sandbox (seccomp + Landlock, from security profile)
        ─▶ script lookup: gen_container script_registry
              (sha256 + signature verified — unregistered ⇒ typed deny + audit)
        ─▶ JIT: hot routes AOT-native, periphery VM with fuel
        ─▶ data: gen_data_component fetchers (SQL/file/ABI/env hybrid sources)
              backed by GenContainerWithTransform (multi-index, parallel sort)
        ─▶ DataTransformer {token} templates ─▶ response
        ─▶ assets: Organic Codec, progressive layers
        ─▶ audit: every allow/deny → encrypted append-only log
```

This is the grocery-server and camera-server pattern from your LOWL document, but with the script source *in the database* (your database-backed script repository with approval workflow), the sandbox *per connection*, and the vault component holding TLS keys and the financial/crypto tokens — sealed by gcgen so the `.so` only opens with `GC_LIBRARY_KEY`, memory-loaded via memfd, never plaintext on disk.

---

## 10. Encryption Placement — the "Finely Designed Choice"

Your instinct is correct: encryption is a cost, and placement is the design. The policy matrix gen_kernel enforces:

| Data | Mechanism | Why here | Cost |
|---|---|---|---|
| Vault contents (keys, tokens, financial) | gcgen component, `chacha_aead` terminal, **sealed `.gcs`** | At rest, small, high-value | Negligible |
| Build manifest + script registry | gcgen sealed manifest; per-script sha256+sig | Integrity, not secrecy | Negligible |
| Kernel modules | **kernel-native `scripts/sign-file`**, ECDSA P-384 (`CONFIG_MODULE_SIG_KEY_TYPE_ECDSA` + `MODULE_SIG_FORCE`) | Kernel verifies its own format; gcgen is not in this path | Boot-time only |
| Boot chain | UEFI Secure Boot + signed UKI | Hardware root of trust | Boot-time only |
| Transport (SRSP/HTTPS) | TLS 1.3 / your AEAD ring sessions | In transit | Per-connection |
| Bulk RAM, page cache, framebuffer | **None** | Encrypting these buys nothing against your threat model and costs everywhere | — |
| User files (optional) | fscrypt/LUKS per profile `security: cnsa` | At rest, opt-in | I/O path |

And the schema rule inherited from gcgen's own security posture: **any cipher pipeline without a `chacha_aead` terminal is rejected at validation** — mixing is not encryption, and the build system refuses to pretend otherwise.

---

## 11. Next Sessions — Implementation Milestones

- **M1:** `gen_kernel.py` skeleton + JSON Schema for `genkernel/v1` + S0–S3 (resolve, verified fetch, kconfiglib configure, build). Deliverable: a bootable `vmlinuz` from one YAML, with `doctor` and the exit-10 dependency contract.
- **M2:** S4/S7/S9 — module signing, custom initramfs, `kernel_artifact.json` handoff into `gen-desktop image`. Deliverable: first bootable LOWL ISO.
- **M3:** S5/S6 — JNI bridge, eBPF/sched_ext programs, vault + settings components via the two factories, sealed manifest.
- **M4:** gen_webserver service + script registry + per-connection sandboxes; Lane B (OSv/Cosmos) definitions.

Three decisions to confirm before M1: **(1)** default channel `longterm → 6.18.y` (recommended) vs. conservative `6.12.y`; **(2)** your first target machine's fingerprint (the Intel workstation, or the laptop you use daily — the fingerprint utility can be a 200-line Python starter); **(3)** whether M2's rootfs is fully distro-less (LOWL init, your documented design) or a Debian-package staging lane for faster bring-up. My recommendation: distro-less from day one — it matches every document you've written, and the CAS makes it affordable.

The abstraction you asked for is now concrete: **one YAML, label-selected profiles, a verified kernel from a known working state, menuconfig as an object model, JIT tailoring where the hardware actually permits it, and your five factories chained into a single signed artifact.** Ready to write M1 whenever you are.
