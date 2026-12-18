Below is a complete GitHub README draft for **gen_kernel**. It treats gen_kernel as the central operating-system build orchestrator, with the YAML configuration as its primary interface and the other projects as cooperating build, runtime, security, and presentation systems.

I've included a comprehensive `gen_kernel.yaml` reference configuration and detailed explanations of its sections and options. One distinction is important: the architecture and capabilities below reflect the supplied design; the YAML example is a consolidated v0.1 reference configuration, not a claim that every option is already implemented in a released parser.

# gen_kernel

### YAML-Driven Operating System Engineering, Kernel Orchestration, Runtime Integration, and Reproducible Image Generation

















---

## 1. Overview

**gen_kernel** is a declarative operating-system construction and kernel orchestration system.

Instead of manually maintaining separate scripts for kernel configuration, compiler selection, hardware tuning, runtime installation, service integration, boot configuration, and image generation, gen_kernel brings these operations together under a single YAML-driven build definition.

The objective is to make an operating-system build describable, repeatable, verifiable, and portable.

A build begins with a YAML document describing the intended machine, kernel profile, CPU architecture, hardware capabilities, runtime environment, services, security requirements, and deployment target.

gen_kernel interprets that document and constructs a build plan.

The build system then resolves the selected profile, fingerprints the target hardware, configures the kernel, verifies source acquisition, manages build dependencies, compiles the required components, assembles runtime packages, and produces a signed artifact set.

The resulting artifacts can be handed to **gen_desktop** for final desktop or device-image assembly.

### Core objectives

- Declarative YAML operating-system configuration.
- Label-selected kernel and hardware profiles.
- Hardware fingerprinting and capability detection.
- CPU-specific compiler and optimization resolution.
- Linux kernel configuration through kconfiglib.
- Cryptographically verified source acquisition.
- Content-addressed build caching.
- Reproducible build outputs.
- eBPF and sched_ext integration.
- Hybrid JIT and AIR runtime packaging.
- Native and portable CPU boot entries.
- Kernel and image footprint enforcement.
- Signed artifact delivery.
- Integration with LOWL, genetic_cipher, gen_data_component, gen_container, gen_desktop, and gen_webserver.

The design separates operating-system orchestration from application generation, encryption, language compilation, data services, and desktop presentation.

---

## 2. The gen_kernel Architecture

gen_kernel is not intended to become one enormous compiler or one monolithic operating-system framework.

It is the orchestration layer connecting specialized systems.

The YAML configuration describes the intended system. gen_kernel resolves that configuration into a build graph and delegates specialized work to the appropriate subsystem.

### System architecture

```
flowchart TD
    YAML["gen_kernel.yaml"] --> PARSER["YAML Configuration Parser"]
    PARSER --> VALIDATOR["Schema Validation"]
    VALIDATOR --> PROFILE["Profile and Label Resolver"]
    PROFILE --> HARDWARE["Hardware Fingerprinting"]
    HARDWARE --> CPU["CPU and Compiler Resolution"]
    CPU --> PLAN["Build Graph and Dependency Planner"]

    PLAN --> SOURCE["Verified Source Acquisition"]
    PLAN --> KCONFIG["Linux Kconfig / kconfiglib"]
    PLAN --> LOWL["LOWL Compiler and AIR"]
    PLAN --> SERVICES["System Services"]
    PLAN --> RUNTIME["Runtime and JIT Packages"]

    SOURCE --> CACHE["Content-Addressed Cache"]
    KCONFIG --> CACHE
    LOWL --> CACHE
    SERVICES --> CACHE
    RUNTIME --> CACHE

    CACHE --> REPRO["Reproducible Build Validation"]
    REPRO --> ARTIFACTS["Artifact Generation"]
    ARTIFACTS --> SIGN["Artifact Signing and Verification"]
    SIGN --> DESKTOP["gen_desktop Image Assembly"]
    DESKTOP --> IMAGE["Bootable System Image"]
```

### 2.1 Configuration parser

The parser reads the YAML document and constructs an internal configuration model.

Its responsibilities include:

- Loading the configuration file.
- Resolving defaults.
- Checking required fields.
- Validating data types.
- Checking supported enumeration values.
- Resolving references to profiles and labels.
- Detecting contradictory settings.
- Producing a normalized build configuration.

The parser should not perform compilation itself. It creates the validated description that the build planner consumes.

### 2.2 Schema validation

Configuration validation is separate from execution.

A configuration may be syntactically valid YAML but still describe an impossible build.

Examples include:

- Selecting an unsupported CPU architecture.
- Requesting an unavailable compiler target.
- Enabling a kernel feature that conflicts with another selected feature.
- Requesting a runtime package that has no compatible target.
- Selecting a boot entry for an architecture that was not built.
- Defining an image footprint smaller than the mandatory artifact set.

Validation should detect these problems before expensive build stages begin.

### 2.3 Profile and label resolution

Profiles allow a system to be described by its intended role rather than by hundreds of individual compiler and kernel options.

A label can identify a particular build class, such as:

- `desktop`
- `workstation`
- `server`
- `embedded`
- `portable`
- `development`
- `low-footprint`
- `realtime`

Labels select or contribute configuration profiles. The final resolved configuration should record which labels and profiles contributed each setting.

When multiple profiles define the same option, gen_kernel needs a deterministic precedence rule. A recommended order is:

1. Built-in defaults.
2. Base profile.
3. Selected role profiles.
4. Hardware-specific profile.
5. Explicit configuration overrides.

Conflicting values should be reported, not silently resolved without an audit trail.

### 2.4 Hardware fingerprinting

Hardware fingerprinting identifies the capabilities of the target system.

The fingerprint can include:

- CPU vendor and family.
- CPU model and stepping.
- Instruction-set extensions.
- Core and thread counts.
- Memory capacity.
- Graphics capabilities.
- Storage interfaces.
- Network interfaces.
- Platform firmware and boot capabilities.

The fingerprint is used to select a compatible kernel profile and determine compiler settings.

Hardware detection should be separated from the build host's identity. A cross-build must be able to describe the intended target machine even when the build runs on a different computer.

The hardware profile should therefore support both detected and explicitly declared target information.

### 2.5 CPU-specific compiler resolution

gen_kernel resolves CPU-specific compiler options rather than assuming that every system should use the same optimization flags.

The principal settings are:

- `march`: the target instruction-set architecture.
- `mtune`: scheduling and optimization tuning.
- Target architecture and ABI.
- Required compiler and linker versions.
- Optional architecture-specific feature policies.

The resolver should distinguish between a native CPU build and a portable build.

A native build can target the detected CPU's capabilities.

A portable build must use a conservative instruction-set baseline that is supported across the intended deployment range.

The system should never select a CPU feature merely because the build host supports it when the target hardware does not.

### 2.6 Linux kernel configuration

Linux kernel configuration is handled through kconfiglib.

The configuration layer provides:

- Kernel source version selection.
- Architecture selection.
- Kernel configuration fragments.
- Explicit kernel symbols.
- Required and forbidden configuration values.
- Dependency validation.
- Final `.config` generation.
- Configuration provenance.

The generated configuration should be reproducible from the YAML definition, selected profile, kernel source revision, and configuration fragments.

### 2.7 Verified source acquisition

Source acquisition is part of the trusted build process.

gen_kernel should verify source provenance before using acquired material.

The intended process is:

1. Resolve the source URL and revision.
2. Download or retrieve the source archive.
3. Verify its expected digest.
4. Verify the associated PGP signature where provided.
5. Record the signing identity and verification result.
6. Reject invalid or untrusted source material according to policy.
7. Store the verified source in the content-addressed cache.

A checksum verifies content identity. A valid signature establishes that the content was signed by a trusted key. These are different checks and should not be treated as interchangeable.

### 2.8 Content-addressed build caching

Build caching avoids repeating work when the inputs to a build stage have not changed.

A cache key should be derived from the complete effective inputs, including:

- Source content digest.
- Source revision.
- Compiler identity and version.
- Target architecture.
- CPU optimization settings.
- Kernel configuration.
- Build flags.
- Dependency identities.
- Relevant environment settings.
- Build-stage implementation version.

The cache must not reuse an artifact merely because its filename matches an earlier artifact.

A content-addressed cache should use the identity of the complete build inputs.

### 2.9 Reproducible builds

A reproducible build aims to produce equivalent artifacts when the same declared inputs are built again under the same defined environment.

gen_kernel should control or record:

- Source revisions.
- Toolchain versions.
- Build flags.
- Configuration fragments.
- Environment variables.
- Build timestamps where controllable.
- Locale and timezone.
- Archive ordering.
- File ownership and permissions.
- Generated metadata.
- Dependency versions.

Build records should distinguish between:

- Identical input configuration.
- Identical source and toolchain inputs.
- Byte-for-byte identical output.
- Functionally equivalent output.

These are different levels of reproducibility.

### 2.10 eBPF and sched_ext

The architecture includes eBPF and sched_ext as optional kernel capabilities.

These integrations can support:

- Extensible kernel-side instrumentation.
- Performance monitoring.
- Scheduling experimentation.
- Custom scheduling policies.
- System observability.
- Specialized workload management.

They must remain subject to kernel configuration, verifier rules, kernel compatibility, and the security policy of the target system.

They are not mandatory components of every build.

### 2.11 Hybrid JIT and AIR packaging

The runtime architecture supports a combination of native execution and portable intermediate representations.

LOWL and AIR provide the systems-language and portable execution foundation.

The intended model allows a system to package:

- Native machine-code components.
- Architecture-specific runtime components.
- Portable AIR modules.
- JIT-enabled runtime components.
- Interpreter or fallback execution components where supported.

A hybrid package can contain a native implementation for a known CPU family and a portable representation for other compatible targets.

The boot and runtime configuration determines which implementation is selected.

### 2.12 Native and portable boot entries

A system can provide more than one boot entry.

A native entry can select an optimized kernel and runtime for a particular CPU class.

A portable entry can select a conservative build intended to operate on a wider range of compatible CPUs.

Each entry should declare its kernel artifact, initramfs, command line, architecture, and compatibility requirements.

The boot configuration should not assume that a native build can run on every machine.

### 2.13 Image footprint enforcement

The system can enforce size budgets for the generated artifacts and final image.

Footprint controls can cover:

- Kernel image.
- Initramfs.
- Runtime packages.
- System services.
- Desktop assets.
- Bootloader assets.
- Combined image size.

A build that exceeds a mandatory limit should fail or produce an explicit policy violation.

The size report should identify which artifacts contribute to the total.

### 2.14 Signed artifact delivery

The final artifact set should be accompanied by metadata describing:

- Artifact names.
- Artifact digests.
- Target architecture.
- Kernel version.
- Build profile.
- Source revisions.
- Toolchain identity.
- Build configuration digest.
- Signature and verification information.

Artifact signing provides a verifiable delivery boundary.

Signing keys should be managed separately from ordinary build configuration. Private signing material should never be embedded in a public YAML file or stored in a build cache.

---

## 3. Relationship to the Other Systems

gen_kernel coordinates the operating-system build. The other systems retain their own responsibilities.

```
flowchart TB
    GK["gen_kernel"]
    GC["genetic_cipher / gcgen"]
    LOWL["LOWL"]
    GDC["gen_data_component"]
    GCONT["gen_container"]
    GD["gen_desktop / CPPUX"]
    GWS["gen_webserver"]

    GK --> GC
    GK --> LOWL
    GK --> GDC
    GK --> GCONT
    GK --> GD
    GK --> GWS
```

### genetic_cipher and gcgen

`genetic_cipher` provides cryptographic facilities and sealed component support.

`gcgen` generates security-enabled components, libraries, interfaces, and tooling.

Their responsibilities include:

- Authenticated encryption.
- Sealed component packaging.
- Encrypted configuration or payload storage.
- Component interface generation.
- C and C++ integration.
- Python and C++ client interfaces.

gen_kernel can consume signed or sealed artifacts produced by these tools.

Kernel-native module signing remains a separate trust mechanism. Encryption of a build manifest does not replace kernel module signature verification.

### LOWL

LOWL provides systems-language compilation and execution infrastructure.

Its role includes:

- Systems-oriented compilation.
- Target-specific code generation.
- AIR production and consumption.
- Architecture-specific compilation.
- Runtime integration.
- Native and portable execution paths.

gen_kernel selects the LOWL target and packages the resulting artifacts. LOWL remains responsible for language compilation.

### gen_data_component

`gen_data_component` produces system services and data-oriented components.

gen_kernel can select these components for inclusion in a system image.

The component should expose a stable interface and declare its dependencies, target architecture, runtime requirements, and packaging metadata.

### gen_container

`gen_container` provides RAM-backed and persistent data services.

It can be integrated into system services that require:

- Fast in-memory storage.
- Persistent data management.
- Container-backed data access.
- Service-level data exchange.

gen_kernel is responsible for selecting and packaging the required services, not reimplementing the container engine.

### gen_desktop and CPPUX

`gen_desktop` and CPPUX provide the native desktop and device-interface layer.

They can produce:

- Desktop environments.
- Kiosk interfaces.
- Device control panels.
- Widgets and dashboards.
- Native interface packages.
- Bootable image assembly.

gen_kernel supplies the kernel, runtime, services, and verified artifacts.

gen_desktop performs the final desktop or device-image assembly.

This separation prevents duplicate image-building logic and keeps kernel orchestration independent from presentation-layer packaging.

### gen_webserver

`gen_webserver` supplies web-facing application and networking services.

Its possible integration points include:

- Networking services.
- Application publishing.
- Script registries.
- Web application hosting.
- Service communication.
- Management interfaces.

gen_kernel determines whether these services belong in a particular system profile and packages their required components.

---

## 4. Configuration: gen_kernel.yaml

The YAML file is the primary declarative input to gen_kernel.

It defines what system should be produced, not the imperative sequence of shell commands required to produce it.

A configuration is divided into logical sections:

| Section           | Responsibility                             |
| ----------------- | ------------------------------------------ |
| `schema`          | Configuration version                      |
| `system`          | System identity and release                |
| `profiles`        | Reusable system profiles                   |
| `labels`          | Role-based selection                       |
| `target`          | Target platform and architecture           |
| `hardware`        | CPU, memory, graphics, storage, networking |
| `kernel`          | Linux source and configuration             |
| `toolchain`       | Compiler and linker selection              |
| `sources`         | Verified source acquisition                |
| `cache`           | Content-addressed build cache              |
| `reproducibility` | Deterministic build controls               |
| `services`        | System services and components             |
| `runtimes`        | Native and portable execution environments |
| `jit`             | JIT policy and target selection            |
| `ebpf`            | eBPF and sched_ext integration             |
| `boot`            | Boot entries and initramfs                 |
| `footprint`       | Artifact and image size limits             |
| `artifacts`       | Packaging and output metadata              |
| `signing`         | Artifact signing and verification          |
| `desktop`         | gen_desktop handoff                        |
| `build`           | Build-stage selection and execution        |

---

## 5. Complete Reference YAML Configuration

The following is a comprehensive reference configuration illustrating the intended v0.1 configuration model.

```
schema:
  name: gen_kernel
  version: "0.1"

system:
  name: "Example Operating System"
  id: "example-os"
  release: "1.0.0"
  description: "Declarative Linux-based system"
  vendor: "Example Organization"
  labels:
    - desktop
    - workstation
    - development

profiles:
  base:
    description: "Common system foundation"
    kernel: standard
    runtimes:
      - native
      - air

  desktop:
    description: "Desktop-oriented system"
    extends:
      - base
    services:
      - system_manager
      - network_manager
      - gen_container
      - gen_data_component
      - gen_webserver

  workstation:
    description: "Development workstation"
    extends:
      - desktop
    runtimes:
      - native
      - air
      - python
      - llvm

  portable:
    description: "Portable CPU baseline"
    cpu:
      march: generic
      mtune: generic
    boot_entry: portable

labels:
  available:
    - desktop
    - workstation
    - server
    - embedded
    - portable
    - development
    - low-footprint

  selected:
    - desktop
    - workstation

target:
  os: linux
  architecture: x86_64
  vendor: pc
  abi: gnu
  endian: little
  cross_compile: false

hardware:
  detect: true
  fingerprint: true

  cpu:
    vendor: auto
    model: auto
    cores: auto
    threads: auto
    features: auto
    march: native
    mtune: native
    portable_baseline: generic

  memory:
    minimum_mb: 2048
    recommended_mb: 8192

  graphics:
    detect: true
    drivers:
      - auto

  storage:
    detect: true
    filesystems:
      - ext4
      - vfat

  networking:
    detect: true
    drivers:
      - auto

kernel:
  family: linux
  version: "stable"
  source:
    url: "https://kernel.org/"
    revision: "configured-revision"
    archive_digest: ""
    signature_required: true

  architecture: x86_64

  config:
    backend: kconfiglib
    base: "config/base.config"
    fragments:
      - "config/desktop.config"
      - "config/security.config"

    symbols:
      CONFIG_64BIT: y
      CONFIG_SMP: y
      CONFIG_MODULES: y
      CONFIG_BPF: y
      CONFIG_BPF_SYSCALL: y

    required:
      - CONFIG_64BIT
      - CONFIG_SMP

    forbidden: []

  modules:
    build: true
    external: []
    signing_required: true

toolchain:
  compiler: gcc
  linker: ld
  make: make
  minimum_versions:
    gcc: "13"
    binutils: "2.40"

  cpu:
    march: native
    mtune: native

  flags:
    c: []
    cxx: []
    linker: []

sources:
  verification:
    digest_required: true
    pgp_required: true
    trusted_keys: "keys/trusted-source-keys"

  repositories:
    - name: linux
      url: "https://kernel.org/"
      revision: "configured-revision"
      signature_required: true

cache:
  enabled: true
  backend: content-addressed
  directory: ".gen_kernel/cache"
  include:
    - source_digest
    - toolchain
    - target
    - kernel_config
    - build_flags
    - dependencies
  verify_hits: true

reproducibility:
  enabled: true
  deterministic_archives: true
  fixed_timestamps: true
  normalized_permissions: true
  normalized_ownership: true
  locale: "C"
  timezone: "UTC"
  record_toolchain: true
  record_sources: true
  compare_artifacts: true

services:
  enabled: true

  components:
    - name: gen_container
      enabled: true
      required: false

    - name: gen_data_component
      enabled: true
      required: false

    - name: gen_webserver
      enabled: false
      required: false

  system:
    manager: systemd
    networking: auto
    logging: auto

runtimes:
  enabled:
    - native
    - air

  air:
    enabled: true
    portable: true
    package: true

  lowl:
    enabled: true
    targets:
      - native
      - air

  python:
    enabled: false

  jvm:
    enabled: false

  msil:
    enabled: false

  llvm:
    enabled: false

jit:
  enabled: true
  mode: hybrid
  native: true
  air: true
  fallback: true
  cache: true

ebpf:
  enabled: true
  bpf: true
  bpf_syscall: true

  sched_ext:
    enabled: false
    required: false

boot:
  bootloader: auto
  default_entry: native
  timeout: 5

  entries:
    - name: native
      description: "CPU-optimized boot"
      architecture: x86_64
      cpu_profile: native
      kernel: native
      initramfs: auto
      portable: false

    - name: portable
      description: "Portable CPU baseline"
      architecture: x86_64
      cpu_profile: generic
      kernel: portable
      initramfs: auto
      portable: true

footprint:
  enabled: true
  limits:
    kernel_mb: 64
    initramfs_mb: 256
    runtime_mb: 1024
    image_mb: 4096

  on_exceed: fail

artifacts:
  output_directory: "dist"
  formats:
    - kernel
    - initramfs
    - manifest
    - checksums

  metadata:
    include_configuration: true
    include_sources: true
    include_toolchain: true
    include_hardware_profile: true

signing:
  enabled: true
  mode: detached
  algorithm: configured
  key_reference: "GEN_KERNEL_SIGNING_KEY"
  verify_after_signing: true
  sign_manifest: true
  sign_artifacts: true

desktop:
  enabled: true
  generator: gen_desktop
  handoff: true

  include:
    - kernel
    - initramfs
    - runtimes
    - services
    - boot_entries
    - manifest

  image:
    assembly: external
    output_directory: "desktop-output"

build:
  jobs: auto
  clean: false
  stages:
    - validate
    - profile
    - hardware
    - toolchain
    - sources
    - kernel_config
    - kernel
    - runtimes
    - services
    - boot
    - footprint
    - reproducibility
    - artifacts
    - signing
    - desktop_handoff

  stop_on_error: true
  report: true
```

**Configuration note:** Values such as `configured-revision`, empty digests, and illustrative source locations must be replaced with real pinned source revisions and verified metadata before a production build. The exact accepted keys and enum values must be enforced by the versioned gen_kernel schema.

---

## 6. YAML Section Reference

This section explains the purpose of each configuration section and its individual options.

### 6.1 `schema`

```
schema:
  name: gen_kernel
  version: "0.1"
```

Identifies the configuration format.

| Option    | Purpose                                                       |
| --------- | ------------------------------------------------------------- |
| `name`    | Identifies the configuration family.                          |
| `version` | Identifies the schema version used to interpret the document. |

Schema versioning allows gen_kernel to evolve without silently changing the meaning of older configurations.

A future parser can provide migration tools when a schema changes.

### 6.2 `system`

```
system:
  name: "Example Operating System"
  id: "example-os"
  release: "1.0.0"
  description: "Declarative Linux-based system"
  vendor: "Example Organization"
  labels:
    - desktop
    - workstation
```

Defines the identity of the operating-system build.

| Option        | Purpose                                       |
| ------------- | --------------------------------------------- |
| `name`        | Human-readable system name.                   |
| `id`          | Stable machine-readable system identifier.    |
| `release`     | Release or build version.                     |
| `description` | Description of the system.                    |
| `vendor`      | Organization or project producing the system. |
| `labels`      | Descriptive system labels.                    |

The `id` should remain stable across releases. The `release` changes when a new version is produced.

Labels describe the system and can be used by the profile-selection process.

### 6.3 `profiles`

Profiles are reusable configuration groups.

```
profiles:
  base:
    description: "Common system foundation"
    kernel: standard

  desktop:
    extends:
      - base
    services:
      - system_manager
      - network_manager
```

| Option        | Purpose                                                 |
| ------------- | ------------------------------------------------------- |
| `description` | Explains the profile's intended role.                   |
| `extends`     | References profiles whose settings should be inherited. |
| `kernel`      | Selects a kernel profile or kernel configuration class. |
| `services`    | Lists services contributed by the profile.              |
| `runtimes`    | Lists runtime environments selected by the profile.     |
| `cpu`         | Provides profile-specific CPU settings.                 |
| `boot_entry`  | Identifies a preferred boot entry.                      |

Profiles make it possible to define a common foundation once and reuse it.

For example, a workstation can extend a desktop profile rather than repeating its entire service and runtime list.

Profile inheritance should be deterministic. Cyclic inheritance must be rejected.

### 6.4 `labels`

```
labels:
  available:
    - desktop
    - workstation
    - server
    - embedded

  selected:
    - desktop
    - workstation
```

Labels select system roles.

| Option      | Purpose                                 |
| ----------- | --------------------------------------- |
| `available` | Labels recognized by the configuration. |
| `selected`  | Labels active for this build.           |

A label can activate a profile, contribute build requirements, or select a hardware policy.

Labels should not be treated as arbitrary shell commands.

The resolver should report which profile and settings each selected label activates.

### 6.5 `target`

```
target:
  os: linux
  architecture: x86_64
  vendor: pc
  abi: gnu
  endian: little
  cross_compile: false
```

Defines the intended target platform.

| Option          | Purpose                                                                       |
| --------------- | ----------------------------------------------------------------------------- |
| `os`            | Target operating-system family.                                               |
| `architecture`  | Target CPU architecture.                                                      |
| `vendor`        | Target platform vendor or platform class.                                     |
| `abi`           | Target application binary interface.                                          |
| `endian`        | Target byte order.                                                            |
| `cross_compile` | Indicates whether the build targets a platform different from the build host. |

Target information is fundamental to compiler selection, kernel configuration, runtime selection, and boot artifact generation.

The target architecture must be distinguished from the host architecture.

### 6.6 `hardware`

Hardware configuration describes the machine being targeted.

```
hardware:
  detect: true
  fingerprint: true
```

| Option        | Purpose                                            |
| ------------- | -------------------------------------------------- |
| `detect`      | Enables hardware capability detection.             |
| `fingerprint` | Enables creation of a target hardware fingerprint. |

#### CPU

```
cpu:
  vendor: auto
  model: auto
  cores: auto
  threads: auto
  features: auto
  march: native
  mtune: native
  portable_baseline: generic
```

| Option              | Purpose                                         |
| ------------------- | ----------------------------------------------- |
| `vendor`            | CPU manufacturer or automatic detection.        |
| `model`             | CPU model or automatic detection.               |
| `cores`             | Physical core count.                            |
| `threads`           | Logical processing-thread count.                |
| `features`          | CPU instruction-set and capability information. |
| `march`             | Compiler instruction-set target.                |
| `mtune`             | Compiler optimization tuning target.            |
| `portable_baseline` | Conservative CPU target for portable builds.    |

`march` and `mtune` have different meanings.

`march` determines which instructions the compiler may emit.

`mtune` influences optimization decisions for a particular CPU while retaining the selected instruction-set compatibility.

A portable boot entry should use a compatible baseline rather than blindly inheriting the native target.

#### Memory

```
memory:
  minimum_mb: 2048
  recommended_mb: 8192
```

| Option           | Purpose                         |
| ---------------- | ------------------------------- |
| `minimum_mb`     | Minimum intended system memory. |
| `recommended_mb` | Recommended memory capacity.    |

These values can inform profile selection and resource validation.

#### Graphics

```
graphics:
  detect: true
  drivers:
    - auto
```

| Option    | Purpose                                                   |
| --------- | --------------------------------------------------------- |
| `detect`  | Detects available graphics hardware.                      |
| `drivers` | Selects graphics driver packages or automatic resolution. |

#### Storage

```
storage:
  detect: true
  filesystems:
    - ext4
    - vfat
```

| Option        | Purpose                              |
| ------------- | ------------------------------------ |
| `detect`      | Enables storage-interface detection. |
| `filesystems` | Selects filesystem support.          |

Filesystem selection must be reflected in kernel configuration and any required userspace tools.

#### Networking

```
networking:
  detect: true
  drivers:
    - auto
```

| Option    | Purpose                                                  |
| --------- | -------------------------------------------------------- |
| `detect`  | Enables network hardware detection.                      |
| `drivers` | Selects network driver packages or automatic resolution. |

### 6.7 `kernel`

The kernel section defines the Linux kernel build.

```
kernel:
  family: linux
  version: stable
  architecture: x86_64
```

| Option         | Purpose                                      |
| -------------- | -------------------------------------------- |
| `family`       | Kernel family.                               |
| `version`      | Requested kernel version or release channel. |
| `architecture` | Architecture used for the kernel build.      |

#### Kernel source

```
source:
  url: "https://kernel.org/"
  revision: "configured-revision"
  archive_digest: ""
  signature_required: true
```

| Option               | Purpose                                         |
| -------------------- | ----------------------------------------------- |
| `url`                | Source acquisition location.                    |
| `revision`           | Pinned source revision or version.              |
| `archive_digest`     | Expected digest of the acquired source archive. |
| `signature_required` | Requires signature verification before use.     |

Production configurations should pin immutable source identities rather than rely on a moving branch name.

#### Kernel configuration

```
config:
  backend: kconfiglib
  base: "config/base.config"
  fragments:
    - "config/desktop.config"

  symbols:
    CONFIG_64BIT: y
    CONFIG_SMP: y

  required:
    - CONFIG_64BIT

  forbidden: []
```

| Option      | Purpose                                      |
| ----------- | -------------------------------------------- |
| `backend`   | Configuration engine.                        |
| `base`      | Base kernel configuration.                   |
| `fragments` | Additional configuration fragments.          |
| `symbols`   | Explicit kernel configuration symbol values. |
| `required`  | Symbols that must be enabled or present.     |
| `forbidden` | Symbols that must not be enabled.            |

The `backend` selects kconfiglib for parsing, resolving, and validating Linux kernel configuration.

`base` supplies the starting configuration.

`fragments` add profile-specific settings.

`symbols` applies explicit values.

`required` and `forbidden` provide policy checks.

A successful configuration should be saved as a generated `.config` and recorded in the build manifest.

#### Kernel modules

```
modules:
  build: true
  external: []
  signing_required: true
```

| Option             | Purpose                                         |
| ------------------ | ----------------------------------------------- |
| `build`            | Enables module compilation.                     |
| `external`         | Lists external module sources or components.    |
| `signing_required` | Requires module signing policy to be satisfied. |

External modules must match the selected kernel ABI and configuration.

Module signing must use the kernel's supported signing mechanism.

### 6.8 `toolchain`

```
toolchain:
  compiler: gcc
  linker: ld
  make: make

  minimum_versions:
    gcc: "13"
    binutils: "2.40"

  cpu:
    march: native
    mtune: native

  flags:
    c: []
    cxx: []
    linker: []
```

| Option             | Purpose                              |
| ------------------ | ------------------------------------ |
| `compiler`         | C compiler selection.                |
| `linker`           | Linker selection.                    |
| `make`             | Build-system executable.             |
| `minimum_versions` | Minimum accepted toolchain versions. |
| `cpu.march`        | Instruction-set target.              |
| `cpu.mtune`        | CPU tuning target.                   |
| `flags.c`          | Additional C compiler flags.         |
| `flags.cxx`        | Additional C++ compiler flags.       |
| `flags.linker`     | Additional linker flags.             |

The resolved toolchain identity must be recorded.

A reproducible build cannot depend on an unrecorded compiler found somewhere on the host system.

### 6.9 `sources`

```
sources:
  verification:
    digest_required: true
    pgp_required: true
    trusted_keys: "keys/trusted-source-keys"
```

| Option            | Purpose                                                                    |
| ----------------- | -------------------------------------------------------------------------- |
| `digest_required` | Requires source digest verification.                                       |
| `pgp_required`    | Requires PGP signature verification where configured by the source policy. |
| `trusted_keys`    | Identifies the trusted source-signing key collection.                      |
| `repositories`    | Lists source repositories and pinned revisions.                            |

Each repository entry can define:

- `name`: source identity.
- `url`: acquisition location.
- `revision`: pinned revision.
- `signature_required`: signature policy for that source.

Source verification should occur before compilation and before a source enters the trusted cache.

### 6.10 `cache`

```
cache:
  enabled: true
  backend: content-addressed
  directory: ".gen_kernel/cache"
  verify_hits: true
```

| Option        | Purpose                                          |
| ------------- | ------------------------------------------------ |
| `enabled`     | Enables build caching.                           |
| `backend`     | Selects the cache implementation.                |
| `directory`   | Cache storage location.                          |
| `include`     | Lists inputs included in cache identity.         |
| `verify_hits` | Verifies cached artifact integrity before reuse. |

The `include` list identifies the inputs that contribute to a cache key.

A cache key should include all material inputs that can affect the output.

The cache must not allow an artifact built for one architecture or kernel configuration to be reused for an incompatible build.

### 6.11 `reproducibility`

```
reproducibility:
  enabled: true
  deterministic_archives: true
  fixed_timestamps: true
  normalized_permissions: true
  normalized_ownership: true
  locale: "C"
  timezone: "UTC"
  record_toolchain: true
  record_sources: true
  compare_artifacts: true
```

| Option                   | Purpose                                |
| ------------------------ | -------------------------------------- |
| `enabled`                | Enables reproducibility controls.      |
| `deterministic_archives` | Normalizes archive generation.         |
| `fixed_timestamps`       | Controls timestamps where supported.   |
| `normalized_permissions` | Normalizes file permissions.           |
| `normalized_ownership`   | Normalizes archive ownership metadata. |
| `locale`                 | Sets a controlled locale.              |
| `timezone`               | Sets a controlled timezone.            |
| `record_toolchain`       | Records compiler and tool versions.    |
| `record_sources`         | Records source identities.             |
| `compare_artifacts`      | Enables output comparison.             |

These settings reduce environmental variation between builds.

They do not guarantee byte-for-byte reproducibility if a build tool embeds uncontrolled timestamps, random identifiers, or machine-specific data. Such sources must also be identified and controlled.

### 6.12 `services`

```
services:
  enabled: true
  components:
    - name: gen_container
      enabled: true
      required: false
```

| Option                  | Purpose                                               |
| ----------------------- | ----------------------------------------------------- |
| `enabled`               | Enables service packaging.                            |
| `components`            | Lists components included in the system.              |
| `components[].name`     | Component identifier.                                 |
| `components[].enabled`  | Enables or disables the component.                    |
| `components[].required` | Makes the component mandatory for a successful build. |
| `system.manager`        | Selects the system service manager.                   |
| `system.networking`     | Selects networking integration policy.                |
| `system.logging`        | Selects logging integration policy.                   |

The service resolver should verify component dependencies and runtime requirements.

The service list can include gen_container, gen_data_component, gen_webserver, and other compatible components.

A component should provide metadata describing its version, ABI, architecture, dependencies, and packaging requirements.

### 6.13 `runtimes`

```
runtimes:
  enabled:
    - native
    - air

  air:
    enabled: true
    portable: true
    package: true

  lowl:
    enabled: true
    targets:
      - native
      - air
```

| Option           | Purpose                                                |
| ---------------- | ------------------------------------------------------ |
| `enabled`        | Selects runtime families for the build.                |
| `air.enabled`    | Enables AIR packaging.                                 |
| `air.portable`   | Requests portable AIR output.                          |
| `air.package`    | Includes AIR artifacts in the package set.             |
| `lowl.enabled`   | Enables LOWL integration.                              |
| `lowl.targets`   | Selects LOWL output targets.                           |
| `python.enabled` | Enables Python runtime packaging.                      |
| `jvm.enabled`    | Enables JVM runtime packaging.                         |
| `msil.enabled`   | Enables MSIL runtime packaging.                        |
| `llvm.enabled`   | Enables LLVM-related runtime or toolchain integration. |

The runtime resolver must verify that each requested runtime is supported by the target architecture and available toolchain.

AIR is intended to provide a portable execution representation. Native artifacts can be included alongside it.

The runtime package should record which execution targets are supported.

### 6.14 `jit`

```
jit:
  enabled: true
  mode: hybrid
  native: true
  air: true
  fallback: true
  cache: true
```

| Option     | Purpose                                  |
| ---------- | ---------------------------------------- |
| `enabled`  | Enables JIT functionality.               |
| `mode`     | Selects the JIT execution policy.        |
| `native`   | Allows native-code execution.            |
| `air`      | Allows AIR-based JIT execution.          |
| `fallback` | Allows a compatible fallback path.       |
| `cache`    | Enables caching of generated JIT output. |

The `hybrid` model allows a runtime to use native code where compatible and AIR-based execution where a portable representation is required.

JIT caching must be associated with the identity of the input module, runtime, compiler, target, and relevant execution settings.

### 6.15 `ebpf`

```
ebpf:
  enabled: true
  bpf: true
  bpf_syscall: true

  sched_ext:
    enabled: false
    required: false
```

| Option               | Purpose                                 |
| -------------------- | --------------------------------------- |
| `enabled`            | Enables the eBPF integration group.     |
| `bpf`                | Requests core BPF support.              |
| `bpf_syscall`        | Requests the BPF system-call interface. |
| `sched_ext.enabled`  | Enables sched_ext support.              |
| `sched_ext.required` | Makes sched_ext support mandatory.      |

eBPF and sched_ext require compatible kernel configuration and runtime support.

An optional feature should not cause an otherwise valid build to fail when it is unavailable. A required feature should.

### 6.16 `boot`

```
boot:
  bootloader: auto
  default_entry: native
  timeout: 5
```

| Option          | Purpose                                           |
| --------------- | ------------------------------------------------- |
| `bootloader`    | Selects or automatically resolves the bootloader. |
| `default_entry` | Selects the default boot entry.                   |
| `timeout`       | Boot-menu selection timeout.                      |
| `entries`       | Defines available boot entries.                   |

Each entry can define:

| Option         | Purpose                                  |
| -------------- | ---------------------------------------- |
| `name`         | Entry identifier.                        |
| `description`  | Human-readable description.              |
| `architecture` | Required architecture.                   |
| `cpu_profile`  | CPU profile used by the entry.           |
| `kernel`       | Kernel artifact or kernel build profile. |
| `initramfs`    | Initramfs artifact or generation policy. |
| `portable`     | Marks the entry as a portable baseline.  |

Native and portable boot entries allow a system to provide optimized and conservative execution paths.

The boot generator should validate that every entry references artifacts that were actually produced.

### 6.17 `footprint`

```
footprint:
  enabled: true
  limits:
    kernel_mb: 64
    initramfs_mb: 256
    runtime_mb: 1024
    image_mb: 4096
  on_exceed: fail
```

| Option                | Purpose                                      |
| --------------------- | -------------------------------------------- |
| `enabled`             | Enables size enforcement.                    |
| `limits.kernel_mb`    | Maximum kernel artifact size.                |
| `limits.initramfs_mb` | Maximum initramfs size.                      |
| `limits.runtime_mb`   | Maximum runtime package size.                |
| `limits.image_mb`     | Maximum final image size.                    |
| `on_exceed`           | Selects the policy when a limit is exceeded. |

The footprint report should identify the size of every major artifact.

The build should not silently discard required components to satisfy a size budget.

### 6.18 `artifacts`

```
artifacts:
  output_directory: "dist"
  formats:
    - kernel
    - initramfs
    - manifest
    - checksums
```

| Option                              | Purpose                                   |
| ----------------------------------- | ----------------------------------------- |
| `output_directory`                  | Destination for generated artifacts.      |
| `formats`                           | Artifact types to produce.                |
| `metadata.include_configuration`    | Includes resolved configuration metadata. |
| `metadata.include_sources`          | Includes source provenance.               |
| `metadata.include_toolchain`        | Includes toolchain identity.              |
| `metadata.include_hardware_profile` | Includes the resolved hardware profile.   |

The artifact manifest should provide a machine-readable record of the build.

It should contain the actual resolved values, not merely the original YAML input.

### 6.19 `signing`

```
signing:
  enabled: true
  mode: detached
  algorithm: configured
  key_reference: "GEN_KERNEL_SIGNING_KEY"
  verify_after_signing: true
  sign_manifest: true
  sign_artifacts: true
```

| Option                 | Purpose                                      |
| ---------------------- | -------------------------------------------- |
| `enabled`              | Enables artifact signing.                    |
| `mode`                 | Selects the signing format or delivery mode. |
| `algorithm`            | Selects the supported signing algorithm.     |
| `key_reference`        | References a protected signing-key source.   |
| `verify_after_signing` | Verifies generated signatures.               |
| `sign_manifest`        | Signs the artifact manifest.                 |
| `sign_artifacts`       | Signs the selected artifacts.                |

The key reference is an identifier, not the private key itself.

Private keys should be provided through an appropriately protected signing environment.

A successful build should report whether signing and post-signature verification succeeded.

### 6.20 `desktop`

```
desktop:
  enabled: true
  generator: gen_desktop
  handoff: true
```

| Option                   | Purpose                                           |
| ------------------------ | ------------------------------------------------- |
| `enabled`                | Enables desktop integration.                      |
| `generator`              | Identifies the image-assembly system.             |
| `handoff`                | Enables artifact handoff.                         |
| `include`                | Selects artifacts to pass to the image assembler. |
| `image.assembly`         | Defines whether image assembly is external.       |
| `image.output_directory` | Identifies the receiving output directory.        |

gen_kernel prepares and validates the operating-system artifacts.

gen_desktop assembles the final desktop or device image.

This boundary keeps the kernel builder independent from the desktop presentation system.

### 6.21 `build`

```
build:
  jobs: auto
  clean: false
  stop_on_error: true
  report: true
```

| Option          | Purpose                                               |
| --------------- | ----------------------------------------------------- |
| `jobs`          | Number of parallel build jobs or automatic selection. |
| `clean`         | Requests cleanup of generated build state.            |
| `stages`        | Selects the ordered build stages.                     |
| `stop_on_error` | Stops execution when a stage fails.                   |
| `report`        | Produces a build report.                              |

The stage list describes the requested build pipeline.

A stage should have a clear input contract, output contract, dependency list, and failure status.

---

## 7. Build Pipeline

A typical gen_kernel build follows this sequence.

### Stage 1 — Validate

- Parse YAML.
- Validate the schema version.
- Check required fields.
- Resolve defaults.
- Validate profile references.
- Detect contradictory settings.

### Stage 2 — Resolve profiles

- Resolve selected labels.
- Load inherited profiles.
- Merge configuration.
- Record configuration provenance.

### Stage 3 — Identify hardware

- Detect hardware where requested.
- Resolve CPU features.
- Construct the hardware fingerprint.
- Separate build-host and target-machine information.

### Stage 4 — Resolve toolchain

- Select compiler and linker.
- Verify minimum versions.
- Resolve architecture and ABI.
- Calculate CPU-specific compiler flags.
- Verify portable target compatibility.

### Stage 5 — Acquire sources

- Resolve pinned source revisions.
- Download or retrieve source archives.
- Verify digests.
- Verify signatures.
- Record provenance.

### Stage 6 — Configure the kernel

- Load base kernel configuration.
- Apply configuration fragments.
- Apply explicit symbols.
- Validate required and forbidden symbols.
- Generate the final kernel `.config`.

### Stage 7 — Build kernel and modules

- Resolve build dependencies.
- Calculate content-addressed cache keys.
- Reuse verified cache artifacts where possible.
- Compile kernel and modules.
- Validate produced artifacts.

### Stage 8 — Build runtimes

- Build LOWL targets.
- Produce AIR packages where requested.
- Package native runtime components.
- Prepare JIT and fallback runtime assets.

### Stage 9 — Build services

- Resolve selected components.
- Verify ABI and dependency compatibility.
- Build or acquire component artifacts.
- Package services.

### Stage 10 — Prepare boot entries

- Assemble kernel and initramfs references.
- Validate architecture compatibility.
- Generate native and portable boot configurations.

### Stage 11 — Enforce footprint

- Measure kernel size.
- Measure initramfs size.
- Measure runtime size.
- Calculate image estimates.
- Enforce configured limits.

### Stage 12 — Reproducibility validation

- Record source and toolchain identities.
- Normalize generated metadata.
- Compare outputs when requested.
- Record reproducibility results.

### Stage 13 — Generate artifacts

- Produce kernel artifacts.
- Produce initramfs artifacts.
- Produce checksums.
- Generate manifests and build reports.

### Stage 14 — Sign

- Sign the manifest.
- Sign selected artifacts.
- Verify signatures.
- Record signing status.

### Stage 15 — Hand off to gen_desktop

- Prepare the handoff directory.
- Include selected kernel and runtime artifacts.
- Include boot configuration.
- Include signed metadata.
- Invoke or prepare the gen_desktop integration.

---

## 8. Artifact Layout

A representative output directory could look like this:

```
dist/
├── kernel/
│   ├── native/
│   │   └── vmlinuz
│   └── portable/
│       └── vmlinuz
│
├── initramfs/
│   ├── native.img
│   └── portable.img
│
├── runtimes/
│   ├── native/
│   └── air/
│
├── services/
│   ├── gen_container/
│   ├── gen_data_component/
│   └── gen_webserver/
│
├── boot/
│   └── entries/
│
├── manifests/
│   ├── kernel_artifact.json
│   └── build_manifest.json
│
├── checksums/
│   └── SHA256SUMS
│
├── signatures/
│   ├── build_manifest.sig
│   └── artifacts.sig
│
└── reports/
    ├── hardware.json
    ├── toolchain.json
    ├── footprint.json
    └── reproducibility.json
```

The exact layout is controlled by the artifact packager and integration contracts.

The important requirement is that every artifact can be traced to its source inputs, target, configuration, and build identity.

---

## 9. Build Manifest

The manifest is the machine-readable description of the build.

A representative manifest:

```
{
  "format": "gen_kernel_artifact",
  "version": "0.1",
  "system": {
    "id": "example-os",
    "release": "1.0.0"
  },
  "target": {
    "os": "linux",
    "architecture": "x86_64",
    "abi": "gnu"
  },
  "kernel": {
    "family": "linux",
    "revision": "configured-revision",
    "configuration_digest": "recorded-digest"
  },
  "profiles": [
    "base",
    "desktop",
    "workstation"
  ],
  "runtimes": [
    "native",
    "air"
  ],
  "artifacts": [],
  "sources": [],
  "toolchain": {},
  "hardware_profile": {},
  "reproducibility": {},
  "signing": {}
}
```

This example illustrates the manifest's structure; real digest and signature values must be generated from the actual build.

The manifest should be consumed by downstream tooling rather than requiring downstream systems to parse the original YAML again.

---

## 10. gen_desktop Integration

The gen_desktop handoff is a deliberate architectural boundary.

gen_kernel produces a verified operating-system artifact set.

gen_desktop consumes that artifact set and builds the final presentation and device image.

The handoff should contain:

- Kernel images.
- Initramfs images.
- Runtime packages.
- Selected system services.
- Boot entries.
- Artifact manifest.
- Checksums.
- Signatures.
- Build metadata.

gen_desktop can then add:

- Desktop environments.
- Native GUI components.
- CPPUX device interfaces.
- Kiosk applications.
- Fonts and visual assets.
- Device-specific layouts.
- Application packages.
- Final bootable image assembly.

The desktop system should not need to rebuild the kernel simply to assemble a different interface.

Likewise, gen_kernel should not need to understand every desktop widget or application layout.

---

## 11. Security and Supply-Chain Model

Security is a property of the entire build chain.

gen_kernel's security model includes several distinct layers.

### Source trust

Sources are identified by pinned revisions and content digests. PGP signatures are verified when required by policy.

### Build-input identity

The cache key includes material build inputs. This prevents accidental cross-target or cross-configuration reuse.

### Kernel security

Kernel configuration, module signing, and boot integration follow Linux kernel mechanisms.

### Component security

genetic_cipher and gcgen can provide authenticated and sealed component artifacts.

### Artifact integrity

Generated artifacts receive checksums and can be signed.

### Delivery verification

The receiving system verifies the artifact manifest and signatures before accepting the package.

### Key management

Private signing keys are not embedded in YAML. Configuration refers to protected key sources.

Encryption, authentication, signatures, and kernel module signing serve different purposes. They should remain distinct in the build architecture.

---

## 12. Hardware Profiles and Portability

The hardware profile determines which optimizations are safe for the target.

A native profile can select more specific CPU instructions.

A portable profile should select an instruction baseline appropriate for the supported deployment range.

The same operating-system project can therefore produce multiple outputs:

| Output          | Intended use                          |
| --------------- | ------------------------------------- |
| Native kernel   | CPU-specific optimization             |
| Portable kernel | Wider CPU compatibility               |
| Native runtime  | Direct target execution               |
| AIR runtime     | Portable execution representation     |
| Hybrid package  | Native and portable execution options |

The hardware fingerprint should be recorded as build metadata.

A cross-compiled artifact must use the declared target profile, not the host machine's detected CPU features.

---

## 13. Configuration and Build Reuse

Profiles, labels, and schema versioning make it possible to maintain several system configurations without duplicating entire YAML files.

For example:

```
config/
├── base.yaml
├── desktop.yaml
├── workstation.yaml
├── server.yaml
├── embedded.yaml
└── portable.yaml
```

The precise include or composition mechanism must be defined by the parser schema. The files above illustrate an organizational convention, not an additional YAML feature.

The final build should always have one normalized configuration representation that records the resolved values and their origins.

---

## 14. Operational Requirements

A production implementation should provide the following operational guarantees.

### Configuration

- Clear schema errors.
- Deterministic profile resolution.
- Explicit conflict reporting.
- Versioned configuration support.
- A resolved-configuration report.

### Build execution

- Dependency-aware stage ordering.
- Parallel execution where safe.
- Controlled failure handling.
- Stage-level logs.
- Cache integrity checks.

### Supply chain

- Pinned source revisions.
- Digest verification.
- Signature verification.
- Toolchain provenance.
- Artifact manifests.

### Output

- Native and portable boot artifacts where selected.
- Runtime and service packages.
- Footprint reports.
- Reproducibility reports.
- Checksums and signatures.
- gen_desktop handoff metadata.

---

## 15. Development Roadmap

The architecture can be implemented incrementally.

### Foundation

- YAML parser.
- Versioned schema.
- Configuration validation.
- Profile inheritance.
- Label selection.
- Resolved configuration output.

### Hardware and toolchain

- Hardware fingerprinting.
- CPU feature detection.
- `march` and `mtune` resolution.
- Cross-compilation support.
- Toolchain version validation.

### Kernel build

- Source acquisition.
- PGP verification.
- Digest verification.
- kconfiglib integration.
- Kernel and module compilation.

### Build infrastructure

- Content-addressed cache.
- Build dependency graph.
- Reproducibility controls.
- Build reports.

### Runtime integration

- LOWL integration.
- AIR packaging.
- Native runtime packaging.
- Hybrid JIT configuration.
- eBPF and sched_ext support.

### System integration

- gen_container.
- gen_data_component.
- gen_webserver.
- genetic_cipher and gcgen sealed components.

### Delivery

- Native and portable boot entries.
- Footprint enforcement.
- Artifact manifests.
- Signing and verification.
- gen_desktop handoff.

---

## 16. Design Principles

gen_kernel follows several important architectural principles.

**Declarative input:** The YAML describes the system rather than embedding a large collection of imperative shell commands.

**Separation of concerns:** Kernel orchestration, language compilation, cryptography, services, and image assembly remain separate systems.

**Target awareness:** Host hardware and target hardware are never assumed to be identical.

**Traceability:** Every generated artifact should be associated with its configuration and source inputs.

**Reproducibility:** Builds should be repeatable and their results measurable.

**Portability:** Native optimization should not eliminate the ability to build portable outputs.

**Explicit security:** Source verification, artifact signing, module signing, encryption, and authentication have separate roles.

**Composable systems:** Each cooperating project should expose a stable integration contract.

---

## 17. Project Status

The architecture and configuration model described here define the intended gen_kernel system.

Individual capabilities should be tracked independently as they are implemented and tested.

A feature should be considered production-ready only when it has:

1. A documented configuration contract.
2. A working implementation.
3. Input validation.
4. A successful build or integration test.
5. A failure-path test.
6. Documented output artifacts.
7. Reproducibility and security checks appropriate to its role.

This distinction is particularly important for source verification, hardware detection, cross-compilation, JIT packaging, signed delivery, and bootable image generation.

---

## 18. Project Vision

gen_kernel is intended to make operating-system construction a coordinated, declarative engineering process.

The YAML configuration becomes the system definition.

Hardware profiles determine the appropriate target.

The kernel configuration and toolchain are resolved from that target.

Verified sources and content-addressed caching provide a controlled build foundation.

LOWL and AIR provide native and portable execution paths.

System components provide data, storage, networking, and application services.

genetic_cipher and gcgen provide cryptographic component capabilities.

gen_desktop turns the resulting operating-system artifacts into desktop, kiosk, appliance, and device images.

Together, these systems establish a modular platform for generating complete operating environments—from kernel and runtime through services and native interfaces—using a consistent, inspectable build description.

**The central idea is simple: describe the machine and the software environment it needs, then let gen_kernel resolve, build, verify, and deliver the operating-system foundation.**

This README gives you the full architectural narrative and a detailed YAML reference in one document. The next implementation-critical step is to make the parser's actual schema match the documented configuration contract, so the README and executable configuration cannot drift apart.&#x20;
