# gen_kernel

**A YAML-driven OS build factory — one definition in, a verified kernel, signed modules, a tailored desktop, and bootable media out.**

![Status](https://img.shields.io/badge/status-prototype%20%2F%20alpha-orange)
![Version](https://img.shields.io/badge/version-1.4.0-blue)
![Schema](https://img.shields.io/badge/schema-genkernel%2Fv1.3-yellow)
![Python](https://img.shields.io/badge/python-3.9%2B-3776AB?logo=python&logoColor=white)
![PyYAML](https://img.shields.io/badge/PyYAML-6.0-green)
![kconfiglib](https://img.shields.io/badge/kconfiglib-optional-lightgrey)
![Linux Kernel](https://img.shields.io/badge/linux--kernel-6.18%20LTS-FCC624?logo=linux&logoColor=black)
![Arch](https://img.shields.io/badge/arch-x86__64%20%7C%20aarch64-informational)
![eBPF](https://img.shields.io/badge/eBPF-sched__ext-9cf)
![C++](https://img.shields.io/badge/C%2B%2B-20%20(downstream)-00599C?logo=cplusplus&logoColor=white)
![Crypto](https://img.shields.io/badge/crypto-genetic__cipher-8A2BE2)
![Safety](https://img.shields.io/badge/block--device%20writes-none-success)
![License](https://img.shields.io/badge/license-MIT-lightgrey)
![PRs](https://img.shields.io/badge/PRs-welcome-brightgreen)

By **Anthony Matarazzo** · (c) 2026 · MIT

---

> ## ⚠️ Prototype — not production software
>
> `gen_kernel` is a **working prototype and reference implementation**. It builds real kernels
> and produces real bootable images, but it has **not** been through hardware-matrix testing,
> failure-mode analysis, security review, or release engineering.
>
> **Do not deploy this to medical, industrial, automotive, financial, aviation, or any
> safety- or compliance-regulated system.** Those deployments require certification work this
> repository does not provide. See [Corporate publishing](#corporate-publishing--production-readiness)
> for the concrete gap list.
>
> Every claim in this README is scoped to what the code actually does. Where a capability is
> delegated to another tool or not yet implemented, it says so.

---

## Table of contents

- [What it does](#what-it-does)
- [Why](#why)
- [The factory chain](#the-factory-chain)
- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [Samples](#samples)
- [Command reference](#command-reference)
- [Stage pipeline](#stage-pipeline)
- [Security model](#security-model)
- [Exit codes and diagnostics](#exit-codes-and-diagnostics)
- [Honest boundaries](#honest-boundaries)
- [Testing status](#testing-status)
- [Repository layout](#repository-layout)
- [Roadmap](#roadmap)
- [Further development possibilities](#further-development-possibilities)
- [Corporate publishing / production readiness](#corporate-publishing--production-readiness)
- [Contributing](#contributing)
- [License](#license)

---

## What it does

`gen_kernel.py` is a single-file Python orchestrator that turns **one declarative YAML system
definition** into a hardware-tailored operating system build.

```

system.yaml ──▶ resolve ──▶ fetch ──▶ configure ──▶ build ──▶ sign
│          │         │           │         │        │
labels +   kernel.org  Kconfig     make      modules  handoff
profiles + PGP/WKD     object      -march    signed   directory
fingerprint verify     model                          │
▼
runtimes ──▶ components ──▶ desktop ──▶ image
│             │              │          │
.cx/.ps/.py   gen_data_      gen_       ISO + qcow2
.lowl/eBPF    component      desktop    vmdk/vdi/vhdx

```

Concretely, it:

- **Resolves** label-selected profiles against a hardware fingerprint and derives the target
  CPU microarchitecture (`-march`, `-mtune`, Kconfig CPU choice) — never from the build host.
- **Fetches and cryptographically verifies** a Linux kernel from kernel.org (PGP against the
  uncompressed tar, signer fingerprint allowlist, WKD key import, EOL rejection).
- **Configures the kernel as an object model**, not as text: base defconfig → fragment merge →
  symbol edits → `olddefconfig` → optional `localmodconfig` trim → a require/forbid validation
  gate that names unmet dependencies → `savedefconfig`.
- **Builds and signs** the kernel and every module (`scripts/sign-file`, ECDSA P-384 by default),
  plus an optional portable fallback kernel for the second boot entry.
- **Stages runtimes**: CXScript `.cx`, VM-only `.ps`, Python, LOWL objects, eBPF programs, and a
  `jlink`-minimised JVM.
- **Builds service components** through `gen_data_component.py` and seals sensitive ones with
  `gcgen.py`.
- **Materialises connectivity** — cloud storage, databases, accounts — as *references*, never
  secrets, with first-boot vault provisioning.
- **Emits a self-contained handoff directory** (`kernel-out/` + `kernel_manifest.json`) that is
  the only interface downstream consumers see.
- **Hands off to the desktop styler** and produces **ISO and VM images**, enforcing a footprint
  budget and a CPU guard.

It **never writes to a block device**. USB media creation is a separate, administrator-privileged
process by design.

---

## Why

Two observations motivate the design.

**Source-built systems are fast; manual configuration is not maintainable.** A hand-tuned Gentoo
kernel is noticeably quicker than a generic distribution kernel — because it is compiled for
*your* CPU with *your* drivers and nothing else. But achieving that by editing strings in
`menuconfig` and `/etc` takes hours and breaks silently. `gen_kernel` makes the same outcome
declarative, validated, and cached: the tuning comes from a fingerprint, the configuration is a
checked object model, and a content-addressed cache means each unique
`(source, config, march, toolchain)` combination compiles exactly once.

**Operating systems should be manufactured, not shipped generic.** This is the *software
printing* model: a hardware fingerprint plus a preference profile produces an image containing
only the components that machine needs. `gen_kernel` is the build-execution layer of that
service.

---

## The factory chain

`gen_kernel` is the orchestrator. It does not reimplement its siblings — it drives them.

| Repository | Role | Invoked as |
|---|---|---|
| **gen_kernel** *(this repo)* | OS build orchestrator | `gen_kernel.py` |
| [gen_desktop](https://github.com/amatarazzoconsulting/gen_desktop) | Desktop styler, compiler, packager, image assembler | `gen_desktop.py` |
| [gen_data_component](https://github.com/amatarazzoconsulting/gen_data_component) | YAML → C++ service components (cppux ABI) | `gen_data_component.py` |
| [genetic_cipher](https://github.com/amatarazzoconsulting/genetic_cipher) | Cipher components, sealed libraries, vendor socket | `gcgen.py` |
| [lowl](https://github.com/amatarazzoconsulting/lowl) | LOWL systems language → x86-64 assembly | `lowlc.py` |
| upstream `gen-desktop` | CXScript bytecode compilation | `gen-desktop bytecode` |

Every delegate is resolved through `build.tools` or `PATH`. A missing tool produces **exit 10**
with the exact configuration key that overrides it — never a silent skip.

---

## Requirements

**Required**

| Component | Minimum | Notes |
|---|---|---|
| Python | 3.9 | Single-file orchestrator |
| PyYAML | 6.0 | Definition parsing |
| Linux build host | — | Kernel build environment |
| `make`, `gcc`/`clang` | GCC 12 / Clang 16 | Kernel compilation |
| `gpg2`, `xz`, `tar` | — | Verified acquisition |

**Optional / stage-scoped**

| Component | Enables |
|---|---|
| `kconfiglib` | Dependency-aware Kconfig validation (falls back to text matching) |
| `cpio` | Custom initramfs assembly |
| `clang` | eBPF / sched_ext program compilation |
| `nasm` | LOWL object assembly |
| `jlink` (JDK 21+) | Minimised JVM runtime |
| `qemu-img` | qcow2 / vmdk / vdi / vhdx conversion |
| `grub-mkrescue`, `xorriso` | Bootable ISO (via the styler) |
| `bsdiff` | Delta delivery |
| Sibling factories | Components, ciphers, desktop, scripts |

Run `doctor` to see exactly what is present.

---

## Install

```bash
git clone https://github.com/amatarazzoconsulting/gen_kernel.git
cd gen_kernel
pip install pyyaml
pip install kconfiglib          # optional but recommended
python3 gen_kernel.py doctor
````

No build step, no package installation. State lives only in the work directory (`./build` by
default) and the content-addressed cache (`~/.cache/gen_kernel/cas`).

---

## Quick start

```bash
# 1. Describe this machine
python3 gen_kernel.py fingerprint -o fingerprints/host.yaml --lsmod fingerprints/host.lsmod

# 2. Start from a complete annotated definition
python3 gen_kernel.py schema > system.yaml

# 3. Validate (no downloads, no compilation)
python3 gen_kernel.py lint system.yaml --strict

# 4. Acquire and verify a kernel
python3 gen_kernel.py fetch system.yaml --download

# 5. Configure and pass the validation gate
python3 gen_kernel.py configure system.yaml

# 6. Build, sign, stage runtimes/components, emit the handoff directory
python3 gen_kernel.py build system.yaml --vault unlocked-vault.json

# 7. Independently verify the handoff
python3 gen_kernel.py manifest build/kernel-out

# 8. Full chain through bootable media
python3 gen_kernel.py chain system.yaml --vault unlocked-vault.json --download
```

Add `--dry-run` to any command to print every external invocation without executing it.

---

## Samples

### 1. Hardware fingerprint

Produced by `gen_kernel.py fingerprint` on the target machine:

```yaml
apiVersion: genkernel/v1.3
kind: hardware_fingerprint
metadata: { name: workstation-01, generated_by: "gen_kernel 1.4.0" }
host_is_build_machine: true
arch: x86_64
cpu:
  vendor: GenuineIntel
  model: "12th Gen Intel(R) Core(TM) i7-12700K"
  threads: 20
  features: [fpu, vme, de, pse, tsc, msr, pae, mce, cx8, apic, sse4_2, avx, avx2, ...]
  isa_level: x86-64-v3
  march: x86-64-v3
memory: { total_kb: 32878592 }
gpu:    [ { pci: "00:02.0 VGA compatible controller: Intel Corporation AlderLake-S GT1" } ]
accel:  [ { pci: "00:08.0 System peripheral: Intel Corporation GNA Scoring Accelerator" } ]
storage: [ { name: nvme0n1, size: "931.5G", rotational: false, model: "Samsung SSD 980 PRO 1TB" } ]
modules: [ nvme, i915, snd_hda_intel, e1000e, ... ]
```

### 2. A minimal system definition

```yaml
apiVersion: genkernel/v1.3
kind: operating_system

metadata:
  name: lowl-minimal
  labels: { arch: x86_64, role: desktop, security: standard }

target:
  arch: x86_64
  fingerprint: fingerprints/host.yaml
  cpu: { march: auto }            # resolved from the fingerprint, never the build host

kernel:
  channel: longterm               # resolved live from kernel.org/releases.json
  reject_eol: true
  config:
    base: x86_64_defconfig
    fragments: [kconfig/core-lowl.config]
    validate:
      require: [CONFIG_DRM, CONFIG_BPF_SYSCALL, CONFIG_SECURITY_LANDLOCK]
      forbid:  [CONFIG_DEVKMEM, CONFIG_PROC_KCORE]
  security:
    module_signing:
      enforce: true
      key_type: ecdsa_p384
      key_ref:  vault://keys/kernel-module
      cert_ref: vault://certs/kernel-module
  handoff:
    dir: build/kernel-out
    manifest: kernel_manifest.json

desktop:
  definition: profiles/classic-workstation.yaml
  script_mode: hybrid
  style: { theme: dark }

image:
  formats: [iso, qcow2]
  footprint: { max_mb: 250 }
```

### 3. Label-selected profiles

Profiles attach only when every label matches, and apply in ascending specificity so narrower
profiles win.

```yaml
# profiles/gaming.yaml
apiVersion: genkernel/v1
kind: kernel_profile
metadata: { name: gaming }
selector:
  matchLabels: { role: gaming }
overlay:
  kernel:
    scheduling: { governor: sched_ext, scheduler: scx_lavd }
    config:
      symbols:
        enable: [CONFIG_PREEMPT, CONFIG_HZ_1000, CONFIG_INTEL_HFI_THERMAL]
    drivers:
      gpu: { nvidia: nvidia_open }
  runtimes:
    ebpf: { programs: [sched_ext, net_qos] }
```

### 4. Connectivity as a record — references, never secrets

```yaml
connections:
  defaults: { encryption: tls13, charset: utf-8, transfer_codec: organic }
  points:
    - name: pg_main
      kind: database
      engine: postgresql
      endpoint: db.internal:5432
      database: app
      auth:
        user:     vault://db/pg_user
        password: vault://db/pg_pass
      tls: { verify: full, ca: vault://certs/internal_ca }

    - name: cloud_s3
      kind: object_store
      provider: s3
      endpoint: https://s3.us-east-1.amazonaws.com
      bucket: lowl-images
      auth:
        type:       sigv4
        access_key: vault://cloud/aws_access
        secret:     vault://cloud/aws_secret
      encryption: { transit: tls13, at_rest: "gcgen:vault_cipher" }

accounts:
  storage: vault
  policy: { plaintext_secrets: forbid, pci: tokenized_only }
  profiles:
    - id: primary
      payment:
        - { label: card_main, token: vault://payment/tok_main, network: visa, last4: "4242" }
```

A literal secret anywhere under `auth:` or in a secret-bearing key is a **validation error**
(`E601`), not a warning. Live credentials enter the vault at first boot via the generated
provisioning script — they are never baked into an image.

### 5. Proprietary drivers over a sealed vendor channel

```yaml
acquisition:
  trust:
    pgp_wkd: [torvalds@kernel.org, gregkh@kernel.org]
    kernel_signers:
      - "647F28654894E3BD457199BE38DBBDC86092693E"   # Greg KH
      - "ABAF11C65A2970B130ABE3C479BE3E4300411886"   # Linus
    vendor_certs:
      - { id: nvidia, pin: "sha256:…", cert: vault://certs/nvidia }
  channels:
    - { name: kernel_org, type: https, verify: [pgp, sha256sums_asc] }
    - name: vendor_nvidia
      type: gcgen_socket
      component: ciphers/driver_link.yaml
      endpoint: drivers.vendor.example:9443
      auth:
        password:            vault://creds/nvidia_pw
        electronic_password: vault://creds/nvidia_epw
      verify: [vendor_sig, sha256, seal]

kernel:
  drivers:
    proprietary:
      - name: nvidia_gsp_firmware
        via: vendor_nvidia
        package: "nvidia-gsp-570.xx"
        license_accept: true
        resign: local_key         # vendor sig proves provenance; local key satisfies MODULE_SIG_FORCE
        install: firmware
```

### 6. A build session

```console
$ python3 gen_kernel.py lint system.yaml --strict
lint: OK  march=x86-64-v3  kconfig=CONFIG_GENERIC_CPU3  isa=x86-64-v3

$ python3 gen_kernel.py fetch system.yaml --download
=== resolve ===
=== fetch ===
  GET https://www.kernel.org/releases.json
  GET https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.18.68.tar.xz
  GET https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.18.68.tar.sign
  $ gpg2 --locate-keys torvalds@kernel.org gregkh@kernel.org
  $ xz -cd linux-6.18.68.tar.xz | gpg2 --status-fd=1 --verify linux-6.18.68.tar.sign -
  $ tar xf linux-6.18.68.tar.xz -C ~/.cache/gen_kernel/cas/src

$ python3 gen_kernel.py build system.yaml --vault unlocked-vault.json
=== configure ===
  $ make -C … O=… ARCH=x86_64 x86_64_defconfig
  $ sh …/merge_config.sh -m -O … out/.config kconfig/core-lowl.config …
  $ …/scripts/config --file out/.config -e DRM_ACCEL -e CXL_BUS -e GENERIC_CPU3 …
  $ make -C … O=… olddefconfig
  $ make -C … O=… savedefconfig
=== build ===
  $ make -C … O=… -j20 bzImage modules
=== sign ===
  $ …/scripts/sign-file sha512 <key> <cert> …/i915.ko
  …
=== handoff ===

kernel handoff: /home/user/build/kernel-out
manifest:       /home/user/build/kernel-out/kernel_manifest.json

$ python3 gen_kernel.py manifest build/kernel-out
OK   vmlinuz-6.18.68-lowl
OK   fallback/vmlinuz-generic
OK   firmware/gsp.bin
modules present: yes
```

### 7. The handoff contract

The kernel pipeline's **only** output interface. Downstream consumers verify the manifest and
never reach into a build tree.

```
build/kernel-out/
├── vmlinuz-6.18.68-lowl        # native, march-tuned
├── fallback/vmlinuz-generic    # portable second boot entry
├── modules/                    # INSTALL_MOD_PATH layout, locally signed
├── firmware/                   # vendor blobs, hashed with provenance
├── defconfig                   # savedefconfig — reproducible minimal config
├── config.full                 # complete .config for audit
├── System.map
└── kernel_manifest.json
```

```json
{
  "abi": 1,
  "kernel": {
    "version": "6.18.68-lowl",
    "path": "vmlinuz-6.18.68-lowl",
    "sha256": "…",
    "cpu": { "march": "x86-64-v3", "mtune": "x86-64-v3", "isa_level": "x86-64-v3" },
    "cmdline": "quiet loglevel=3"
  },
  "config":  { "defconfig_sha256": "…", "validated": ["CONFIG_MODULE_SIG_FORCE", "…"] },
  "modules": { "dir": "modules/", "signed": 214, "signing_cert": "…" },
  "firmware": [
    { "path": "firmware/gsp.bin", "sha256": "…",
      "provenance": { "channel": "vendor_nvidia", "vendor_sig": "verified-by-channel" } }
  ],
  "fallback":   { "path": "fallback/vmlinuz-generic", "sha256": "…" },
  "provenance": { "source_signer": "647F2865…693E", "lockfile": "gen_kernel.lock.json" }
}
```

### 8. Virtual-machine output

```bash
python3 gen_kernel.py chain system.yaml --vault unlocked-vault.json --download
# → build/desktop/image/lowl-minimal-x86-64-v3.iso
# → build/desktop/image/lowl-minimal.qcow2

qemu-system-x86_64 -m 4G -enable-kvm \
  -drive file=build/desktop/image/lowl-minimal.qcow2,if=virtio
```

No privileges required. No block device is touched.

---

## Command reference

| Command | Purpose |
|---|---|
| `doctor` | Probe Python, libraries, and every external tool |
| `schema` | Print a complete annotated system definition |
| `fingerprint` | Detect local hardware; `-o OUT.yaml`, `--lsmod OUT.lsmod` |
| `lint` | Resolve and validate — the CI gate |
| `resolve` | Print the merged specification and CPU resolution as JSON |
| `fetch` | S0–S1: verified kernel and vendor acquisition |
| `configure` | S0–S2: Kconfig object model and validation gate |
| `build` | S0–S7: kernel, signing, runtimes, components, handoff |
| `chain` | S0–S10: full pipeline through bootable media |
| `connections` | Emit `connections_store` and first-boot provisioning only |
| `manifest DIR` | Independently verify a handoff directory |
| `kconfig` | Interactive `menuconfig` passthrough, recaptured as `defconfig` |
| `clean` | Remove the work directory; `--yes` required, `--cas` optional |

**Common flags:** `--strict` · `--dry-run` · `--download` · `--offline` · `--no-cache` ·
`--work DIR` · `--vault FILE` · `--report text|json`
**`build` / `chain` additionally:** `--stage NAME` (stop after a named stage)

---

## Stage pipeline

| Stage | Action | Cacheable | Status |
|---|---|:---:|---|
| `resolve` | Merge profiles, validate, resolve CPU | ✅ | Implemented |
| `fetch` | Verify kernel PGP, acquire vendor packages, write lockfile | ✅ | Implemented |
| `configure` | defconfig → fragments → symbols → gate → savedefconfig | ✅ | Implemented |
| `build` | `bzImage` + modules, optional fallback kernel | ✅ | Delegates to `make` |
| `sign` | `scripts/sign-file` per module | ❌ | Delegates to kernel tooling |
| `runtimes` | `.cx` / `.ps` / `.py` / `.lowl`, eBPF, `jlink` JVM | ✅ | Partial (see boundaries) |
| `components` | Service plugins, sealed ciphers, connectivity | ✅ | Delegates to factories |
| `handoff` | `kernel-out/` + manifest + initramfs | ❌ | Implemented |
| `desktop` | Styler emission | ✅ | Delegates to `gen_desktop.py` |
| `image` | ISO and VM formats, footprint gate | ✅ | Delegates to styler |
| `deliver` | Signing and delta record | ❌ | Partial |

Signing, handoff, and delivery are never cached — they are key-bound or authoritative. Every
execution, hit or miss, appends to `build/ledger.jsonl` so a build is reconstructible after the
fact.

---

## Security model

**Acquisition trust tiers.** Kernel tarballs are verified by PGP against the *uncompressed* tar
with the signer fingerprint checked against an allowlist. Vendor packages travel over a sealed
`gcgen` socket with an outer TLS pin and an inner AEAD channel, and must carry a vendor
signature. Binary channels require TLS plus a repository signature or pinned hash. Every failure
is fatal; there is no fallback mirror that bypasses verification. Every success is recorded in
`gen_kernel.lock.json`.

**Secrets.** Validation walks the merged specification. Secret-bearing keys and direct `auth`
children must be `vault://`, `sealed:`, or `env:` references. Only the module signing key and
certificate must resolve at build time, supplied through `--vault FILE` (an unlocked export).
Failure to resolve stops the build — a throwaway key is never generated.

**Signing.** Vendor signatures establish provenance; a kernel with `MODULE_SIG_FORCE` still
requires local re-signing, which the `sign` stage performs. Firmware is hashed and IMA-measured
rather than re-signed.

**Boot safety.** The resolved ISA level is written into the initramfs CPU guard, so an
incompatible machine produces a clean diagnostic instead of an illegal-instruction crash. A
portable fallback kernel is available as a second boot entry.

**Footprint.** `image.footprint.max_mb` is a hard gate, not an aspiration.

**The USB boundary.** No code path opens a block device. Requesting `usb` as an output format is
a validation error (`E801`). Removable media belongs to a separate, privileged writer.

---

## Exit codes and diagnostics

| Code | Meaning |
|:---:|---|
| `0` | Success |
| `1` | Validation failure |
| `2` | Usage error |
| `4` | Compile or link failure |
| `6` | Asset failure |
| `7` | Acquisition failure |
| `8` | Image or footprint failure |
| `10` | **Missing dependency** (reserved, never reused) |

Diagnostic codes are stable and grouped: `E0xx` schema · `E1xx` acquisition/trust ·
`E2xx` target/CPU · `E3xx` Kconfig · `E4xx` build/scripts · `E5xx` components ·
`E6xx` secrets/connections · `E8xx` image/footprint · `E9xx` dependencies.
`--report json` emits machine-readable diagnostics; `--strict` promotes warnings to errors.

---

## Honest boundaries

These are stated plainly because a prototype earns trust by being accurate about itself.

| Area | Reality |
|---|---|
| **AIR containers** | `lowlc.py` emits x86-64 **assembly**. The orchestrator assembles ELF objects and records that AIR packaging is a separate, unbuilt tool. |
| **Python runtime** | Recorded as *declared* until a binary root or acquisition channel supplies an interpreter. Nothing is fabricated. |
| **Minimal init** | A shell script that mounts essentials and execs the supervisor — not a static 50 KB binary. |
| **JIT placement** | The System JIT is a privileged **user-space** supervisor, not ring 0. In-kernel tailoring is eBPF / sched_ext, which is the sanctioned path. |
| **Delta delivery** | Recorded as available when `bsdiff` is present; the diff itself is not yet computed. |
| **Performance figures** | Boot-time and memory numbers in the LOWL design documents are **targets**, not measurements produced by this tool. |
| **Cross-architecture** | x86-64 is the tuned path. aarch64 resolves to generic tuning; RISC-V is untested. |

---

## Testing status

| Component | Status |
|---|---|
| Schema validation, label merging, CPU resolution | Exercised on sample definitions |
| PGP verification path | Exercised against kernel.org releases |
| Kconfig fragment merge and gate | Exercised on `x86_64_defconfig` |
| Full kernel compile | **Not** validated across a hardware or version matrix |
| Module signing / Secure Boot | **Not** validated end-to-end |
| Boot of produced media | **Not** validated on physical hardware |
| Vendor gcgen socket channel | **Not** validated against a live vendor endpoint |
| VM image boot | **Not** validated across hypervisors |
| Failure injection / recovery | **Not** tested |

Assume everything is untested until you have tested it yourself.

---

## Repository layout

```
gen_kernel/
├── gen_kernel.py            # the orchestrator (single file)
├── README.md
├── LICENSE                  # MIT
├── docs/
│   └── MANUAL.md            # production reference manual
├── profiles/                # label-selected kernel overlays
├── kconfig/                 # configuration fragments
├── fingerprints/            # hardware records + lsmod captures
├── components/              # gen_data_component definitions
├── ciphers/                 # gcgen component definitions
├── bpf/                     # sched_ext / oom / net programs
├── scripts/                 # .lowl / .cx / .ps / .py sources
└── examples/                # complete system definitions
```

---

## Roadmap

**M1 — Foundation.** Schema, resolver, verified fetch, Kconfig object model, `doctor`,
dependency contract. *Deliverable: a bootable `vmlinuz` from one YAML.*

**M2 — Media.** Module signing, custom initramfs, handoff contract, styler image integration.
*Deliverable: the first bootable ISO.*

**M3 — Services.** JNI bridge, eBPF/sched_ext programs, vault and settings components, sealed
manifest. *Deliverable: a system that boots into a working supervisor.*

**M4 — Publishing.** `gen_webserver`, script registry, per-connection sandboxes, `gen_media`
writer, delta updates. *Deliverable: a repeatable build-and-publish service.*

---

## Further development possibilities

The architecture is deliberately extensible. These are the directions it invites.

### Near term

- **sched_ext scheduler library.** Compile a catalogue of BPF schedulers from YAML policy —
  latency-aware for gaming, layered for server fleets, throughput-oriented for batch — and
  hot-swap them at runtime without reboot. This is the real "kernel JIT tailoring" path.
- **DAMON-driven memory policy.** Declare reclaim, hugepage, and zswap behaviour per profile and
  let the kernel apply it live.
- **AIR container packaging.** A genuine object-based executable format with unmangled names,
  per-object versioning, lazy compilation, and per-object signatures — replacing the ELF stopgap.
- **`gen_media` writer.** The privileged USB process this pipeline deliberately excludes, with
  device confirmation, write verification, and integrity re-check.
- **Reproducible-build verification.** Rebuild from the lockfile and `defconfig` on a second host
  and diff the artefacts bit-for-bit.

### Medium term

- **Build farm.** One fingerprint per machine, a shared content-addressed cache, parallel stage
  execution — the software-printing service at scale.
- **Binary-delta updates.** Compute and sign block-level diffs between channel heads so updates
  transfer tens of megabytes rather than whole images.
- **DQAL grammar registration.** Compile the Database Query and Analysis Language grammar at
  build time and register it with the hybrid JIT, so data services ship with their own query
  language.
- **Polyglot object bus.** Extend the C-ABI seam to JVM (JNI), .NET (P/Invoke), and LLVM (MCJIT)
  with one versioned, unmangled naming scheme.
- **SBOM and attestation.** Emit a software bill of materials and a signed build attestation
  alongside every manifest.

### Longer term / research

- **Managed unikernel lanes.** OSv for JVM-as-kernel, Cosmos/IL2CPU for MSIL-as-kernel, and
  `lowlc -f kernel` for bare-metal LOWL — appliance images where the managed runtime *is* the
  kernel.
- **Measured boot.** TPM 2.0 PCR extension, vault keys sealed to platform state, and remote
  attestation of the running image.
- **Hardware-in-the-loop CI.** A rack of representative machines that boots every produced image
  and reports before anything is published.
- **AI-assisted profile synthesis.** Learn which component selections and compiler flags produce
  the best results per hardware class, and propose profiles automatically — with a human
  approval gate before anything ships.

---

## Corporate publishing / production readiness

This prototype is a **starting point**, not a releasable product. Before any organisation ships
images produced by this pipeline, the following must exist. None of it is implemented here.

**Release engineering**
- Versioned, signed release artefacts with a documented support and EOL policy
- Kernel channel policy: which LTS branches are supported, for how long, and CVE triage SLAs
- Reproducible-build verification across at least two independent builders
- Rollback and recovery paths tested under power loss and partial update

**Key custody and signing**
- A documented key ceremony; signing keys held in an HSM, never in a JSON export
- Secure Boot key hierarchy (PK / KEK / db) with a managed enrolment process
- Separate development, staging, and production signing identities
- Revocation procedures for compromised keys and withdrawn images

**Quality assurance**
- A hardware qualification matrix covering every supported platform
- Boot, suspend/resume, driver, and stress testing on physical hardware
- Failure-injection testing: corrupt downloads, truncated writes, missing tools, disk-full
- Fuzzing of the YAML parser, Kconfig gate, and manifest verifier

**Compliance and legal**
- Licence audit — note that `GenContainerWithTransform` is **GPL-3.0** while sibling projects
  are MIT; linking boundaries must be reviewed
- Export-control review for the cryptographic components
- SBOM generation and vulnerability monitoring for every shipped component
- Recorded third-party and vendor-driver licence acceptance per image

**Sector certification (only where applicable)**
- Medical (IEC 62304), automotive (ISO 26262), industrial (IEC 61508), aviation (DO-178C), and
  payment (PCI DSS) deployments each require a formal qualification programme that this
  repository does **not** provide and cannot substitute for.

**Operations**
- Signed update channel with delta verification and staged rollout
- Telemetry policy that is opt-in, anonymised, and documented
- Incident response and forensic audit-trail retention

---

## Contributing

Contributions are welcome, particularly:

1. **Hardware testing reports** — the single most valuable contribution. Boot an image on real
   hardware and report the fingerprint, the definition, and the outcome.
2. **Kconfig fragments** for specific hardware classes and use cases.
3. **sched_ext programs** and the YAML policy that generates them.
4. **Failure-mode coverage** — what breaks, and how it should fail cleanly.
5. **Documentation corrections** — especially anywhere the manual overstates what is implemented.

Please keep the CLI surface, exit codes, and diagnostic codes stable within a major version, and
never introduce a silent fallback for a missing dependency.

---

## License

MIT — see [LICENSE](LICENSE).

Sibling projects carry their own licences. `GenContainerWithTransform` is GPL-3.0-or-later;
review linking boundaries before redistribution.

---

## Acknowledgements

Built on the Linux kernel and the work of its maintainers. Cryptographic verification uses GnuPG
and the kernel.org Web Key Directory. Scheduler tailoring uses eBPF and `sched_ext`. Image
assembly uses GRUB, `xorriso`, and `qemu-img`.

Part of the LOWL software-printing pipeline:
**[lowl](https://github.com/amatarazzoconsulting/lowl)** ·
**[gen_desktop](https://github.com/amatarazzoconsulting/gen_desktop)** ·
**[gen_data_component](https://github.com/amatarazzoconsulting/gen_data_component)** ·
**[genetic_cipher](https://github.com/amatarazzoconsulting/genetic_cipher)**

---

*Describe the machine once. Build it everywhere.*
````

---

**Two notes on using this:**

The badges are static `shields.io` URLs, so they render immediately with no repository configuration. When you add CI, swap the status badge for a workflow badge (`…/actions/workflows/ci.yml/badge.svg`) and add coverage — but only once the tests genuinely exist, since the prototype warning is currently the honest signal.

The **Corporate publishing** section is deliberately long. Your vision documents describe aviation, medical, and financial product types; a reader arriving from those documents needs to see plainly that a build orchestrator is not a qualification programme. Stating that boundary in the README protects both you and anyone who deploys it.
