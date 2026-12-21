# gen_kernel 1.4.0 — corrective update notes

This package preserves the original single-file orchestrator and its existing README, detailed documentation, and license. `gen_kernel.py` contains the source corrections listed below.

## Applied fixes

- Use the resolved `make` executable rather than assuming `make` is on PATH in kernel configuration/build commands.
- Normalize common machine architecture names to Linux kernel `ARCH` names (`x86_64`/`i386` → `x86`, `aarch64` → `arm64`, `riscv64` → `riscv`, `ppc64` → `powerpc`, `s390x` → `s390`). Apply this consistently to Kconfig and kernel make invocations.
- Select architecture-aware default Kconfig targets and kernel image targets/paths.
- Validate configured Kconfig fragment paths before merging.
- Honor YAML `build.download` as well as the CLI download option.
- Ensure resolve-stage context is populated even when stage artifacts are cached, and restore the acquisition lock from the lock file on fetch cache hits.
- Skip missing optional runtime script paths with a diagnostic rather than attempting to copy them.
- Fail handoff when the expected kernel image is absent.
- Harden manifest reading: validate JSON structure, required kernel metadata, file path containment, hashes, and module-directory presence.
- Avoid reporting a delta as generated when no previous channel artifact was supplied.
- Validate image-builder report output and reported artifact paths instead of accepting an empty/missing report as success.
- Use the resolved make executable and architecture mapping for the Kconfig menuconfig path.
- Write CAS artifact metadata atomically before publishing its completion marker.

## Validation performed

- `python -m py_compile gen_kernel.py`
- `python gen_kernel.py --version`
- `python gen_kernel.py --help`
- `python gen_kernel.py schema`
- `python gen_kernel.py doctor`
- `python gen_kernel.py fingerprint -o <temporary-yaml>`
- Import-level smoke checks for recursive merge, secret validation, CAS put/get, and Linux `ARCH` normalization.

## Important limits

These checks are syntax, CLI, and focused smoke tests. They are **not** a full Linux kernel build, cross-architecture build matrix, module-signing test, boot test, or end-to-end ISO/VM image test. Those require the matching kernel source tree, architecture toolchains, signing material, external runtime/component tools, and image builder.

The current orchestrator still delegates several capabilities to external tools. In particular, Python runtime staging is declared rather than fully provisioned; the `.cx` path records desktop compilation metadata rather than proving a complete compiled runtime; image creation is delegated to the desktop/image toolchain; and delta payload creation is not implemented without a prior channel artifact input. The initramfs handoff references `/opt/lowl/bin/lowl_supervisor`; this package does not establish that the external supervisor binary is built and installed. Therefore, do not interpret a successful orchestration run as proof of a bootable production OS without integration and boot testing.
