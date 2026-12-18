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

Confirmed against current kernel sources before writing this: mainline now ships a native-CPU build option (`CONFIG_X86_NATIVE_CPU`, new in Linux 6.16, enables `-march=native` for kernel builds) [[5]], and the graysky2 compiler patch (now `kernel_compiler_patch`) still provides the finer per-microarchitecture targets as an out-of-tree patch [[23]]. Both facts are wired into the design below.

This is **gen_kernel schema v1.1** — an additive delta over the v1 foundation document. Three changes: the runtime tier now natively accepts **`.cx` and `.ps` scripts**, a **Python lane** joins JVM/MSIL/LLVM, and the **target CPU drives a native image footprint** all the way to the ISO.

---

## 1. Script Runtimes: `.cx`, `.ps`, and the Compilation Contract

Your gen_desktop repo already defines the two script forms — `main.cx` (AOT-eligible core) and `user.ps` (VM-only, sandboxed, fuel-limited). gen_kernel adopts that contract verbatim and makes it an **OS-level** declaration, not just an application-level one. The same scripts that build a desktop app can now build the boot chain.

**Extension policy (enforced by schema validation, not convention):**

| Extension | Lane | Allowed modes | Compiler | Lands in | Privilege |
|---|---|---|---|---|---|
| `.cx` | Core CXScript | `aot` \| `vm` \| `hybrid` | gen-desktop CX compiler → C++20 (AOT) or `.cxb` bytecode (VM) | Supervisor binary / initramfs | Tier 1 (System JIT) or Tier 2 |
| `.ps` | Peripheral/policy script | **`vm` only** — schema rejects `aot` on `.ps` | gen-desktop bytecode compiler → embedded `const uint8_t[]` | Rootfs script registry | Tier 2, always fuel-limited |
| `.lowl` | LOWL systems | AIR (interp → baseline → optimizing) | lowlc / AIR pipeline | Supervisor + services | Tier 1 or Tier 2 |
| `.py` | Python (§2) | interpreted \| frozen | CPython / Nuitka | Rootfs | Tier 2 by default |

Both backends resolve imports through the **same host registry** — so a `.cx` compiled to C++20 and a `.ps` running as bytecode call the identical `gen_data_component` plugin ABI. One object bus, no drift.

```yaml
runtimes:
  system_jit:
    engine: lowl_air
    supervisor: true
    capabilities: [CAP_SYS_ADMIN, CAP_NET_ADMIN, CAP_SYS_NICE]
    scripts:                              # the boot chain, declared
      - { source: scripts/init.lowl }                     # PID-1 bring-up
      - { source: scripts/supervisor.cx, mode: aot }      # compiled into supervisor
      - { source: scripts/compositor.cx, mode: aot }
      - { source: scripts/desktop_policy.ps, mode: vm,    # hot-swappable policy
          sandbox: strict, fuel: 300000 }

  application_jit:
    engine: lowl_air
    scripts:
      - { source: scripts/user/*.ps, mode: vm, sandbox: strict, fuel: 300000 }
      - { source: scripts/widgets/*.cx, mode: hybrid }    # core AOT, marked scripts VM
    sandbox: { seccomp: profiles/app.bpf, landlock: [/usr, /home, /var/lib/lowl] }

  cxscript:
    compiler: gen_desktop                 # reuse src/cppux_build/cx — never a second parser
    cppux_source: ../cppux-native
    build_cppux_plugin: true              # VM canvas plugin (46 ops) built at S5
    bytecode_dir: build/cxb               # .ps → .cxb, embedded as byte arrays
    registry: gen_container://system/script_registry
    require: { sha256: true, signature: true }   # unregistered script → typed deny
```

**Pipeline (stage S5, extended):** `gen-desktop bytecode script.ps -o script.cxb` for every `.ps`; the CX AOT emitter lowers `.cx` cores into the generated supervisor C++20; `vm_boot.cpp` attaches the VM and the cppux canvas plugin; every artifact's sha256 + signature is written into the script registry and the sealed manifest. This is exactly your LOWL Platform document's database-backed script repository — now populated at build time, verified at load time.

---

## 2. The Python Option

Python joins the managed-runtime table with the same honesty rules as JVM/MSIL: ring-3 only, Tier 2 by default, everything declared and frozen at build time.

```yaml
runtimes:
  python:
    enabled: true
    version: "3.12"
    mode: embedded                # system_service | embedded | frozen
    embed:
      static: true                # static CPython, zipped stdlib, no test modules
    packages:
      lockfile: python/requirements.lock    # hash-pinned; like cppux.lock.json
      download: false             # exit 10 unless --download authorizes acquisition
    scripts:
      - { source: scripts/provision.py }        # first-boot wizard
      - { source: scripts/telemetry.py, sandbox: strict }
    sandbox:
      seccomp: profiles/py.bpf
      landlock: [/var/lib/lowl, /home]
      rlimits: { cpu_s: 30, as_mb: 256, nofile: 64 }
    tier: application             # schema warns loudly if set to system
```

| Mode | What ships | Footprint cost | Use |
|---|---|---|---|
| `system_service` | Full CPython staged as an early service | ~45 MB | Provisioning, admin tooling, dev images |
| `embedded` | Static CPython + zipped stdlib, test modules stripped | ~12–18 MB | Default for desktop images |
| `frozen` | Nuitka-compiled single binaries per script (experimental flag) | ~5–10 MB/app | Kiosk/appliance, no interpreter exposed |

Two rules inherited from your own design laws: **no runtime `pip`** — wheels are resolved from the lockfile at S5 and vendored into the image (nothing discovered at runtime); and **host Python ≠ target Python** — the orchestrator (`gen_kernel.py`) runs on the build host's interpreter and is never shipped unless this block asks for it. Also note the JVM lane gets the same footprint treatment via `jlink --add-modules` (~50 MB custom runtime instead of a ~300 MB JDK) when `jvm.minimal: true`.

---

## 3. `target.cpu`: The CPU Is Now a First-Class Build Input

This is the Gentoo lesson made declarative: your source-built Gentoo machine was fast because of `-march` tuning plus a trimmed config. gen_kernel now takes the CPU and propagates it **everywhere** — kernel, cppux, gcgen components, data components, JIT policy.

```yaml
target:
  arch: x86_64
  cpu:
    march: auto                  # auto | native | x86-64-v2/v3/v4 | alderlake | znver4 | …
    mtune: auto
    isa_level: auto              # resolved psABI level, recorded in manifest
    kernel_opt: auto             # kconfig choice derived from march (table below)
    uarch_patch: false           # true → apply graysky2 kernel_compiler_patch
    flags_extra: []              # e.g. ["-fno-plt"] — appended, never replacing march
  fingerprint: fingerprints/workstation.yaml
```

**Resolution rule (critical):** `march: auto` resolves from the **target fingerprint**, never from the build host. `native` is only legal when `fingerprint.host == build_host` — otherwise the schema rejects it. This is what makes a build farm correct: one factory produces tuned images for machines it has never run on.

**CPU → kernel Kconfig → flags mapping:**

| march input | Mainline Kconfig (6.18 LTS) | With uarch_patch [[23]] | KCFLAGS / CXXFLAGS |
|---|---|---|---|
| `x86-64` (portable) | `CONFIG_GENERIC_CPU` | — | (none) |
| `x86-64-v2` | `CONFIG_GENERIC_CPU2` | — | `-march=x86-64-v2` |
| `x86-64-v3` | `CONFIG_GENERIC_CPU3` | — | `-march=x86-64-v3` |
| `x86-64-v4` | `CONFIG_GENERIC_CPU4` | — | `-march=x86-64-v4` |
| `alderlake` (i7-12700K) | `GENERIC_CPU3` + KCFLAGS | `CONFIG_MALDERLAKE` | `-march=alderlake -mtune=alderlake` |
| `znver4` | `GENERIC_CPU3` + KCFLAGS | `CONFIG_MZEN4` | `-march=znver4 -mtune=znver4` |
| `native` (host==target) | `CONFIG_X86_NATIVE_CPU` [[5]] | — | `-march=native` |

Mainline ≥6.9 carries the psABI level options, and ≥6.16 adds the true `-march=native` switch [[5]]; exact uarch names come from the graysky2 patch, which gen_kernel applies through the existing `kernel.source.patches[]` mechanism — hash-pinned like everything else [[23]].

**Propagation (stage S0 computes once, every factory consumes):**

| Consumer | Mechanism |
|---|---|
| Kernel (S2/S3) | Kconfig choice + `KCFLAGS="-march=… -mtune=…"` |
| cppux / gen-desktop (S8) | `CXXFLAGS` + CMake args into `--cppux-source` build |
| gcgen components (S6) | `toolchain.opt` + arch flags in generated cipher YAML |
| gen_data_component (S6) | `build.extra_flags: ["-march=…"]` |
| JIT (runtime) | Fingerprint seeds the policy; **CPUID at boot still gates** AVX-512/SVE emission — build-time march and run-time detection are complementary, never substituted |

Cache keys gain the CPU dimension: `(source hash, config hash, march/mtune, toolchain hash)`. Label taxonomy gains `isa/x86-64-v3` etc., so profiles can match on instruction level, not just vendor.

---

## 4. Native Image Footprint

The CPU declaration now feeds a **footprint budget** that is a build gate, not an aspiration.

```yaml
image:
  footprint:
    max_mb: 250                  # S9 fails with typed error if exceeded
    kernel_modules: localmod     # localmod | whitelist | all
    lsmod_source: fingerprints/workstation.lsmod   # captured by detection utility
    strip: true
    lto: thin                    # kernel thin-LTO (clang) where supported
    kernel_compress: zstd
    initramfs: minimal           # only fingerprint drivers + registry + integrity DB
    squashfs_compress: zstd
```

The big lever is `make LSMOD=… localmodconfig` — the kernel's own mechanism for trimming a config to the modules actually loaded on the target machine, driven here by the fingerprint's `lsmod` capture instead of the build host. Combined with the driver whitelist, this is what turns a distro-scale kernel into your documented ~28 MB class kernel.

**Realistic budget (workstation, embedded Python, no JVM):**

| Artifact | Budget |
|---|---|
| vmlinuz (trimmed, zstd) | ~9 MB |
| Modules (localmod-pruned, signed) | ~20 MB |
| Initramfs (minimal) | ~10 MB |
| Supervisor + cppux + AOT `.cx` + plugins + fonts/icons | ~55 MB |
| Python embedded + vendored wheels | ~15 MB |
| **ISO (squashfs/zstd)** | **~90–130 MB** |

Kiosk without Python/JVM lands ~60–80 MB. S9 measures actual sizes, writes them per-component into the manifest, and fails the build if `max_mb` is breached — the same typed-failure discipline as the dependency contract.

---

## 5. The ISO: Native Entry + Portable Fallback + CPU Guard

A `-march=x86-64-v3` kernel will not boot on a v2 machine — it dies on an illegal instruction before it can explain itself. gen_kernel handles this explicitly:

```yaml
image:
  media: iso
  boot_entries:
    - { name: "LOWL (native, x86-64-v3)", kernel: native, default: true }
    - { name: "LOWL (portable fallback)", kernel: generic }   # second S3 pass, GENERIC_CPU
  cpu_guard: enforce             # initramfs init checks CPUID vs manifest.isa_level
                                 # before exec supervisor → clean diagnostic, not a crash
  assemble_via: gen_desktop      # gen-desktop image --kernel-manifest …
```

The handoff contract grows three fields, and the ISO name carries the CPU:

```json
{ "kernel": { "…": "…" },
  "cpu": { "march": "alderlake", "mtune": "alderlake", "isa_level": "x86-64-v3" },
  "footprint": { "total_bytes": 118437888, "per_component": { "vmlinuz": 9437184, "…": 0 } },
  "fallback_kernel": { "path": "cas/…/vmlinuz-generic", "sha256": "…" } }
```

```bash
gen_kernel chain os.yaml --download        # S0–S9, CPU resolved from fingerprint
# → build/lowl-workstation-alderlake.iso   (native default entry + fallback + guard)
```

**Stage table delta:** S0 resolves `target.cpu` → march/mtune/Kconfig/flags for all factories; S2 adds the Kconfig CPU choice + `localmodconfig`; S3 adds KCFLAGS and the optional fallback-kernel pass; S5 compiles `.cx`/`.ps` and stages Python; S9 enforces the footprint gate and emits the dual-entry ISO. Everything else — PGP-verified fetch, fragment merge, module signing, sealed manifest — is unchanged from v1.

Ready to fold this into the M1 implementation: the schema validator gains the `.ps`-mode rule, the march resolver, and the footprint gate as its three new test cases. Which machine's fingerprint do we capture first — the workstation, or your daily laptop?

This is **gen_kernel schema v1.2**, moving from architecture into the concrete factory chain. By integrating the **LOWL Platform**, the **Hybrid Multi-Language JIT**, the **AIR Executable Format**, and the **WebTable/GenContainer** database models from your documentation, we can now define exactly how the kernel, the web server, and the polyglot runtimes are compiled, sealed, and packaged into the native ISO.

Here is the continuation of the `gen_kernel` blueprint, focusing on the **AIR/JIT integration**, the **`gen_webserver` publishing container**, and the **Python orchestrator skeleton**.

---

## 1. The Hybrid JIT & AIR Packaging (Stage S5 Extension)

Your *Hybrid Computer Language Parser* document describes a JIT that auto-detects C, C++, Python, Go, JS, etc., and emits native x86-64/ARM64/RISC-V. In the `gen_kernel` pipeline, we don't just ship the JIT interpreter; we use it at **build time** to pre-compile the OS's core scripts into the **AIR (Object-Based Executable) format**, and then embed the JIT into the `lowl_supervisor` for runtime user scripts.

```yaml
runtimes:
  hybrid_jit:
    enabled: true
    engine: lowl_multi_lang_jit
    target_arch: x86_64           # Resolved from target.cpu
    simd_features: [AVX2, SSE42]  # Resolved from hardware fingerprint
    optimization_level: O2        # O0, O1, O2, O3, Os, Oz
    
    # Pre-compile core OS scripts into AIR containers at build time
    air_packages:
      - name: lowl_core
        source: scripts/core/*.lowl
        output: build/air/lowl_core.air
        sign: true                # Signed via genetic_cipher
      - name: system_services
        source: scripts/services/*.py   # Python parsed by Hybrid JIT
        output: build/air/services.air
        
    # Box type and object registry configuration
    object_model:
      unmangled_names: true       # Human-readable AIR symbols
      versioning: semantic        # Major.Minor.Patch.Build
      late_binding: true          # OOXF format support
```

**How it works in the pipeline:**
1. **S5 (Runtimes)** invokes the Hybrid JIT compiler on the `scripts/` directory.
2. The JIT parses Python, LOWL, or JS, generates the AST, applies the `Optimizer` (constant folding, SIMD vectorization), and emits native machine code via the `X86_64Encoder`.
3. The output is packaged into `.air` containers (which include the index, bytecode, signatures, and Organic Codec compression).
4. These `.air` files are placed into the `initramfs` or rootfs, ready to be memory-mapped and executed by the System JIT at boot without runtime compilation overhead.

---

## 2. `gen_webserver`: The Publishing Container & Script Registry

You requested a web server that acts as a publishing container, utilizing `gen_container` (MapDB/WebTableSystem) for data services, and a JIT tailored for running scripts from a database-backed source tree. This is the **Grocery Store / AI Writing Assistant** model applied to the OS layer.

```yaml
services:
  gen_webserver:
    definition: components/webserver.yaml  # Built via gen_data_component
    engine: lowl_http_server
    tls:
      cert: vault://certs/server.crt
      key: vault://certs/server.key
      
    # The Script Registry (Database-backed, approval workflow)
    script_registry:
      backend: gen_container            # Uses WebTableSystem / MapDB
      database_path: /var/lib/lowl/scripts.db
      require_signature: true           # Scripts must be signed to execute
      hot_reload: true                  # JIT recompiles on DB update
      
    # Publishing & Routing (Compiled via DQAL / Transform Container)
    routes:
      - path: "/"
        handler: scripts/index.lowl     # JIT compiled to native
      - path: "/api/data"
        handler: scripts/query.dqal     # Database Query & Analysis Lang
        sandbox: read_only              # Landlock + Seccomp profile
        
    # Hybrid Protocol Support
    protocols: [http, h2, websocket, srsp]
    
    # Data Transform & Templating
    transforms:
      engine: organic_codec             # For image/asset compression
      template_cache: true              # Caches HTML/JSON transforms
```

**The Security & Execution Model:**
When a request hits `/api/data`, the `gen_webserver` doesn't interpret a string. It looks up the compiled AIR object in the `script_registry` (backed by `WebTableSystem`). The JIT's `CallRegistry` maps the HTTP request to the native function pointer. If an admin uploads a new script to the database, the `System JIT` compiles it in the background, verifies the `genetic_cipher` signature, and hot-swaps the route without dropping connections.

---

## 3. The Python Orchestrator: `gen_kernel.py` (M1 Implementation)

This is the actual Python skeleton for the factory chain. It adopts the **gen-desktop dependency contract** (exit code 10 for missing deps, explicit `--download` authorization) and uses `kconfiglib` for object-oriented kernel configuration.

```python
#!/usr/bin/env python3
"""
gen_kernel.py - The YAML-driven OS Build Factory
Part of the LOWL Software Printing Service pipeline.
"""

import sys
import os
import yaml
import json
import hashlib
import subprocess
from pathlib import Path
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# Import gen-desktop dependency contract conventions
EXIT_OK = 0
EXIT_VALIDATION = 1
EXIT_CLI = 2
EXIT_COMPILE = 4
EXIT_MISSING_DEP = 10 

@dataclass
class BuildContext:
    spec: dict
    cas_dir: Path
    download_allowed: bool
    fingerprint: dict
    resolved_cpu: dict

class Stage:
    def __init__(self, name: str):
        self.name = name
    def cache_key(self, ctx: BuildContext) -> str: ...
    def run(self, ctx: BuildContext, inputs: dict) -> dict: ...

class S0_Resolve(Stage):
    def __init__(self): super().__init__("resolve")
    def run(self, ctx: BuildContext, inputs: dict) -> dict:
        # Merge base YAML + label-matched profiles + hardware fingerprint
        # Resolve target.cpu -> march, mtune, Kconfig flags
        print("[S0] Resolving profiles and hardware fingerprint...")
        ctx.resolved_cpu = resolve_cpu_target(ctx.spec, ctx.fingerprint)
        return {"spec_hash": hash_dict(ctx.spec)}

class S1_Fetch(Stage):
    def __init__(self): super().__init__("fetch")
    def run(self, ctx: BuildContext, inputs: dict) -> dict:
        # Fetch Linux kernel tarball, verify PGP (WKD), unpack to CAS
        print("[S1] Fetching and verifying kernel source...")
        kernel = ctx.spec['kernel']
        version = kernel.get('version', '6.18.68') # Default to current LTS
        tarball = f"linux-{version}.tar.xz"
        
        # Implementation of PGP verify + sha256 cross-check goes here
        src_dir = ctx.cas_dir / f"src/linux-{version}"
        return {"source_dir": str(src_dir), "version": version}

class S2_Configure(Stage):
    def __init__(self): super().__init__("configure")
    def run(self, ctx: BuildContext, inputs: dict) -> dict:
        # Use kconfiglib to merge fragments, apply symbols, validate
        print("[S2] Generating .config via kconfiglib...")
        src_dir = inputs["source_dir"]
        
        # Apply CPU specific Kconfig (e.g., CONFIG_X86_NATIVE_CPU or graysky2 patch)
        cpu_flags = ctx.resolved_cpu.get('kconfig_flags', [])
        
        # Run olddefconfig, save defconfig
        config_hash = hashlib.sha256(open(f"{src_dir}/.config", "rb").read()).hexdigest()
        return {"config_hash": config_hash, "source_dir": src_dir}

class S5_HybridJIT(Stage):
    def __init__(self): super().__init__("hybrid_jit")
    def run(self, ctx: BuildContext, inputs: dict) -> dict:
        # Compile LOWL/Python/JS scripts into AIR containers
        print("[S5] Compiling Hybrid JIT scripts to AIR format...")
        air_dir = ctx.cas_dir / "air"
        air_dir.mkdir(exist_ok=True)
        
        # Invoke lowlc / Hybrid JIT compiler
        # lowlc --target x86_64 --simd AVX2 -O2 scripts/core.lowl -o air/core.air
        return {"air_dir": str(air_dir)}

class S9_Image(Stage):
    def __init__(self): super().__init__("image")
    def run(self, ctx: BuildContext, inputs: dict) -> dict:
        # Handoff to gen-desktop image assembly
        print("[S9] Assembling ISO via gen-desktop...")
        # gen-desktop image --kernel-manifest build/kernel_artifact.json
        return {"iso_path": "build/lowl-workstation.iso"}

def resolve_cpu_target(spec: dict, fingerprint: dict) -> dict:
    """Translates target.cpu into compiler and kernel flags"""
    cpu = spec.get('target', {}).get('cpu', {})
    march = cpu.get('march', 'auto')
    
    if march == 'auto' and fingerprint:
        march = fingerprint.get('cpu', {}).get('march', 'x86-64-v3')
        
    # Map to KCFLAGS and CXXFLAGS
    return {
        "march": march,
        "cflags": f"-march={march} -mtune={march} -O2",
        "kconfig_flags": ["CONFIG_GENERIC_CPU3"] if "v3" in march else []
    }

def hash_dict(d: dict) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()

def main():
    if len(sys.argv) < 2:
        print("Usage: gen_kernel.py <os.yaml> [--download]")
        sys.exit(EXIT_CLI)
        
    yaml_path = sys.argv[1]
    download_allowed = "--download" in sys.argv
    
    with open(yaml_path) as f:
        spec = yaml.safe_load(f)
        
    # Load hardware fingerprint if specified
    fp_path = spec.get('target', {}).get('fingerprint')
    fingerprint = {}
    if fp_path and os.path.exists(fp_path):
        with open(fp_path) as f:
            fingerprint = yaml.safe_load(f)
            
    ctx = BuildContext(
        spec=spec,
        cas_dir=Path.home() / ".cache/gen_kernel/cas",
        download_allowed=download_allowed,
        fingerprint=fingerprint,
        resolved_cpu={}
    )
    ctx.cas_dir.mkdir(parents=True, exist_ok=True)
    
    # The Stage DAG
    pipeline = [
        S0_Resolve(),
        S1_Fetch(),
        S2_Configure(),
        S5_HybridJIT(),
        S9_Image()
    ]
    
    inputs = {}
    for stage in pipeline:
        print(f"\n{'='*20} Running {stage.name} {'='*20}")
        inputs = stage.run(ctx, inputs)
        
    print("\n[SUCCESS] gen_kernel pipeline complete.")
    sys.exit(EXIT_OK)

if __name__ == "__main__":
    main()
```

---

## 4. The Hardware Fingerprint Utility (`lowl_fingerprint.lowl`)

To feed the `gen_kernel` pipeline, the user runs a minimal LOWL script on their *current* machine (Windows/Linux/macOS) to generate the `fingerprint.yaml`. This script uses the LOWL Hardware Abstraction objects.

```lowl
// fingerprint_generator.lowl
import lowl.system.hardware.cpu
import lowl.system.hardware.gpu
import lowl.system.hardware.pci
import lowl.filesystem.File

let cpu = lowl.system.hardware.cpu.get_info()
let gpus = lowl.system.hardware.gpu.list_devices()
let pci = lowl.system.hardware.pci.scan()

let fingerprint = {
    "apiVersion": "genkernel/v1",
    "kind": "hardware_fingerprint",
    "metadata": {
        "name": cpu.model,
        "hash": lowl.utils.hash.sha256(cpu.model + pci.to_string())
    },
    "cpu": {
        "vendor": cpu.vendor,
        "model": cpu.model,
        "cores": cpu.cores,
        "threads": cpu.threads,
        "march": detect_march(cpu.instruction_sets), // e.g., "alderlake" or "x86-64-v3"
        "simd": cpu.instruction_sets,
        "hfi": cpu.has_feature("HFI")
    },
    "gpu": gpus.map(func(g) {
        return {"vendor": g.vendor, "model": g.model, "vram_mb": g.vram}
    }),
    "accel": detect_npu(pci) // Intel IVPU, AMD XDNA, etc.
}

lowl.filesystem.File.write("fingerprint.yaml", lowl.utils.yaml.stringify(fingerprint))
print("Hardware fingerprint saved to fingerprint.yaml")
```

## Next Steps for M1 (Milestone 1)

We now have the complete architectural bridge between:
1. **The YAML Schema** (defining the OS, CPU, JIT, and Web Server).
2. **The Python Orchestrator** (`gen_kernel.py` executing the DAG).
3. **The LOWL/Hybrid JIT** (compiling the OS logic into AIR).
4. **The Hardware Fingerprint** (driving the native CPU footprint).
