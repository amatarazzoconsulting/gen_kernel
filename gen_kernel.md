# gen_kernel 1.4.0 — Technical Documentation

**YAML-driven Linux kernel acquisition, configuration, compilation, module staging, and LOWL handoff.**

Copyright (c) 2026 Anthony Matarazzo · MIT License

## 1. Scope of this release

This release repairs and hardens the Linux-kernel build path in the `gen_kernel.py` program. It is intentionally explicit about the boundary between a kernel handoff and a complete bootable distribution.

Implemented in this program:

- YAML loading and validation, profile overlays, secret-reference checks.
- Target architecture mapping (`x86_64` → Linux `ARCH=x86`, `aarch64` → `arm64`, `riscv64` → `riscv`).
- Pinned Linux source acquisition from kernel.org mirrors.
- SHA-256 pin checking when a digest is supplied.
- Fail-closed OpenPGP verification using a configured full fingerprint allowlist.
- Safe archive member validation before extraction.
- Kconfig base selection, fragments, symbol operations, and required/forbidden checks.
- Real Linux kernel image and module compilation.
- Optional kernel module signing.
- Module installation into a staging tree and optional rootfs.
- Kernel handoff directory, artifact hashes, and manifest verification.
- Optional deterministic initramfs generation from a supplied, populated root filesystem.

Not represented as completed features in 1.4.0:

- A complete root filesystem distribution/bootstrapper.
- LOWL supervisor compilation or installation (the executable must be supplied in the rootfs).
- `gen_data_component`, genetic_cipher sealed-channel, gen-desktop, or gen_webserver build adapters.
- Partitioned disk installation, bootloader installation, ISO/VM image generation, delta delivery, or USB writing.

The earlier 1.3.0 implementation created empty raw disks and described some integrations without actually producing their outputs. Version 1.4.0 removes those false completion claims rather than emitting misleading artifacts. USB writing remains a separate privileged `gen_media` responsibility.

## 2. Requirements

### Host

- Python 3.10 or newer.
- PyYAML: `python3 -m pip install PyYAML`.
- Linux build host recommended.
- `make`, a supported C compiler/toolchain, `bc`, `bison`, `flex`, `openssl`, `perl`, `python3`, `xz`, `tar`.
- `gpg` when PGP verification is enabled (enabled by default).
- `cpio` and `gzip` only when generating an initramfs.
- `kconfiglib` is optional; without it, required/forbidden Kconfig checks use the generated `.config` text.

Install typical Debian/Ubuntu build dependencies:

```bash
sudo apt-get update
sudo apt-get install build-essential bc bison flex libssl-dev libelf-dev \
  dwarves libncurses-dev perl python3 python3-yaml python3-pip xz-utils \
  tar gnupg cpio gzip
python3 -m pip install --user kconfiglib
```

Linux kernel build prerequisites vary by distribution and selected kernel configuration. Consult the Linux kernel documentation for the chosen release.

## 3. Quick start

1. Copy `example.yaml` and pin a Linux version that exists on kernel.org.
2. Independently verify the official Linux release-signing fingerprint and place the full fingerprint in `acquisition.trust.kernel_signers`.
3. Run `lint` before downloading or compiling.
4. Authorize network acquisition explicitly with `--download`.

```bash
python3 gen_kernel.py doctor
python3 gen_kernel.py lint example.yaml
python3 gen_kernel.py resolve example.yaml
python3 gen_kernel.py fetch example.yaml --download
python3 gen_kernel.py configure example.yaml --offline
python3 gen_kernel.py build example.yaml --offline
python3 gen_kernel.py manifest build/kernel-out
```

`--download` is an explicit authorization for network acquisition. `--offline` prevents network access. A missing cached tarball or signature causes an error in offline mode. The `fetch`, `configure`, and `build` commands share the cache path configured in YAML.

For a command-plan preview:

```bash
python3 gen_kernel.py build example.yaml --dry-run --download
```

Dry-run does not download source or execute build tools. It may create the work directory and small planning metadata; it is not a transactional filesystem sandbox.

## 4. Command reference

| Command | Purpose |
|---|---|
| `doctor` | Report Python and build-tool availability. |
| `lint DEFINITION` | Validate the YAML, profiles, target architecture, and secret references. |
| `resolve DEFINITION` | Write the normalized specification and CPU resolution to the work directory. |
| `fetch DEFINITION` | Acquire and authenticate the pinned Linux source. |
| `configure DEFINITION` | Fetch source and generate/validate the Linux `.config`. |
| `build DEFINITION` | Compile Linux image and modules, stage modules/rootfs, write kernel handoff and manifest. |
| `manifest DIRECTORY` | Verify every file recorded in `kernel_manifest.json`, including the kernel image. |

Common options for build commands:

- `--download`: authorize missing network downloads.
- `--offline`: prohibit network access.
- `--dry-run`: print commands without executing external tools.
- `--no-cache`: reserved for cache policy compatibility; the current kernel source cache is content-checked using its extraction stamp and source tarball digest.
- `--work PATH`: override the work directory.

Exit codes: `0` success, `1` validation, `2` usage/interruption, `4` build/tool failure, `7` acquisition/trust failure, `8` image-policy failure, `10` missing dependency.

## 5. YAML configuration reference

### Root fields

- `apiVersion`: `genkernel/v1` or a compatible `genkernel/v1/...` value.
- `kind`: must be `operating_system`.
- `metadata`: requires a lowercase `name`; `labels` are used for profile selectors.
- `profiles`: paths to profile YAML files, relative to the definition directory.
- `target`: target architecture, CPU policy, and optional fingerprint file.
- `kernel`: Linux version, source mirror, Kconfig, security, and handoff policy.
- `acquisition`: source trust policy.
- `build`: parallelism, cache, offline policy, and tool overrides.
- `image`: optional root filesystem input and initramfs policy.
- `runtimes`, `components`, `connections`, `desktop`, `delivery`: retained as declarative integration metadata; not compiled by this kernel-focused release.

### `profiles`

A profile file has optional `priority`, a `selector.matchLabels` mapping, and an `overlay` mapping:

```yaml
priority: 40
selector:
  matchLabels:
    platform: workstation
overlay:
  kernel:
    config:
      symbols:
        enable: [PREEMPT]
```

Matching profiles are applied in ascending priority, then ascending selector specificity, then path order. Later values override earlier values. Mappings merge recursively. Lists replace by default; use `{+items: [...]}` to explicitly append to an existing list.

### `target`

`arch` supports `x86_64`, `aarch64`, `arm64`, and `riscv64`. The program translates the public target name to Linux's `ARCH` value and kernel image location. In particular, 64-bit x86 uses `ARCH=x86` and `arch/x86/boot/bzImage`, not `ARCH=x86_64`.

`cpu.march` accepts `generic`, `auto`, x86-64 ISA levels, `native`, or a compiler-specific march string. `native` is rejected unless the fingerprint explicitly declares `host_is_build_machine: true`. Cross builds should use a conservative explicit target baseline. `mtune` and `flags_extra` add tuning/compiler flags; validate custom flags against the chosen kernel toolchain.

`fingerprint` is a YAML path relative to the definition. It can declare `host_is_build_machine`, `cpu.march`, and `cpu.features`. The fingerprint is target metadata; do not infer a cross target from the build host.

### `kernel`

- `version`: required pinned version, e.g. `6.18.68`. Moving channel names are deliberately rejected for reproducible acquisition.
- `source.mirror`: kernel.org mirror base. The source path is derived from the major version.
- `source.sha256`: optional independently verified SHA-256 pin.
- `config.base`: Kconfig defconfig target or `file:relative/path`.
- `config.fragments`: ordered Kconfig fragment paths.
- `config.symbols.enable`, `disable`, `module`: symbol lists.
- `config.symbols.set`: typed values; booleans select enable/disable, integers use numeric Kconfig assignment, `y/m/n` select tristate state, and other strings use string assignment.
- `config.validate.require` and `forbid`: symbols that must be enabled or disabled after `olddefconfig`.
- `security.module_signing.enabled`: opt-in module signing. When enabled, `key_ref` and `cert_ref` are required. Use `env:VARIABLE_NAME` references whose environment values are paths to the PEM key and certificate. Do not put key material in YAML.
- `handoff.dir`: output directory relative to the definition directory.
- `handoff.manifest`: manifest filename (the verifier currently expects the conventional `kernel_manifest.json`; keep the default).

### `acquisition.trust`

`require_pgp` defaults to true. `kernel_signers` must contain full 40- or 64-character hexadecimal fingerprints. An empty allowlist fails closed. The program downloads the Linux `.tar.xz` and corresponding `.tar.sign`, verifies the signature over the decompressed tar stream, and checks the reported signing fingerprint against the allowlist. GPG key import/trust establishment is an operator responsibility; provision the trusted key into the build user's GPG keyring through a separately verified process. Never trust a key merely because it was fetched from a keyserver during the build.

### `build`

- `jobs`: positive integer or `auto`.
- `cache`: source/cache directory.
- `offline`: prohibit acquisition network access.
- `tools`: executable overrides, e.g. `make: /opt/toolchain/bin/make`.
- `work_dir`: optional build work directory.

### `image`

`rootfs_source` is optional and must point to an existing directory under the definition directory. When provided, it must contain `/sbin/init` and `/bin/sh` (or `/usr/bin/sh`). The builder installs the just-built Linux kernel at `/boot/vmlinuz` and modules below `/lib/modules`, then creates a deterministic `newc` cpio archive compressed with gzip. Without a rootfs source, the program still creates the kernel handoff but does **not** claim that a bootable initramfs or full OS image exists.

`formats` is retained for future image backends. `usb` is rejected because raw media writing is deliberately delegated to `gen_media`.

### Secret references

Keys whose names imply secrets (password, secret, token, API key, access key, private key) must contain references, never literal credentials. Supported forms are `env:NAME`, `vault://path/to/value`, and `sealed:...`. In this release, module signing resolves environment references; vault references can be resolved through the configured `security.vault_file`. Sealed references are runtime-only and are not resolved by the kernel builder.

## 6. Linux build and artifact layout

Typical work tree:

```text
build/
├── resolved.json
├── kernel-build/              # Linux O= output tree
├── module-staging/
│   └── lib/modules/<release>/ # modules_install output
├── rootfs/                    # optional copied root filesystem + kernel/modules
├── initramfs-<version>.cpio.gz # only when rootfs_source is configured
└── build_summary.json

build/kernel-out/
├── vmlinuz-<version>-lowl     # actual Linux kernel image (bzImage on x86_64)
├── modules/                   # installed module tree
├── config.full
├── System.map
└── kernel_manifest.json
```

The handoff manifest includes the Linux version, architecture mapping, kernel SHA-256, Kconfig digest, module signing count, CPU selection, source provenance, and hashes for all staged files. `manifest` re-hashes the artifacts and rejects missing, modified, or path-escaping entries.

## 7. Important security and operational notes

- Run builds as an unprivileged user. Do not run the compiler pipeline as root.
- Use a dedicated GPG keyring with independently verified Linux signing keys.
- Pin the Linux version and, where practical, a separately verified SHA-256 digest.
- Treat the build cache as untrusted until the source archive digest and PGP signature have been checked.
- Keep private signing keys outside the repository and use restricted file permissions or a hardware-backed signing service.
- This manifest is an integrity manifest, not a digital signature. It does not claim authenticity against an attacker who can rewrite both artifacts and manifest. For signed release attestations, add a detached signature using an independently managed signing key and verify it outside the build host.
- Module signing requires the matching public certificate to be trusted by the target kernel configuration and boot policy. Signing modules alone does not enable Secure Boot trust.
- The kernel handoff is not a complete bootable image. A bootable distribution additionally needs a real root filesystem, init, required shared libraries, firmware, bootloader configuration, partition/filesystem creation, and an installation/image backend.

## 8. Troubleshooting

- `E104`: add a full, independently verified PGP fingerprint to `kernel_signers`.
- `E102/E105`: authorize download with `--download`, or populate the cache before using `--offline`.
- `E201/E202`: choose a target-safe CPU baseline; do not use `native` for cross-builds.
- `E301/E302`: inspect `.config`, Kconfig dependencies, and fragment ordering.
- `E402`: inspect the kernel build log and verify the selected architecture's image target.
- `E411`: ensure module-signing environment variables point to readable key/certificate files.
- `E501`: supply a valid root filesystem containing `/sbin/init` and a shell if you want an initramfs.

## 9. Development and validation

```bash
python3 -m py_compile gen_kernel.py
python3 gen_kernel.py lint example.yaml
python3 gen_kernel.py build example.yaml --dry-run --download
```

A real kernel build requires the host dependencies listed above, a valid release-signing keyring, an allowlisted fingerprint, network authorization or a populated cache, and sufficient disk space. The CI smoke checks should test syntax, YAML lint, architecture mapping, signature allowlist rejection, source archive path rejection, manifest tamper detection, and a real build in a controlled Linux runner.
