# gen_kernel — Production Manual

**Schema:** `genkernel/v1`  **Orchestrator:** `gen_kernel.py`  **Revision:** 2026-12 (Part I of V)

---

## 0. About this manual

### 0.1 Scope

This manual documents the declarative surface of `gen_kernel`: every YAML section, every option, the parameter type system, and the contracts by which `gen_kernel` hands work to the rest of the factory — `gen_desktop` (cppux / `cppux-build`), `gen_data_component`, `gen_container` / `gc_codegen.py`, `genetic_cipher` / `gcgen`, the `lowl` systems compiler, and `gen_webserver`. Implementation source lives in a separate document and is not reproduced here.

### 0.2 Reading conventions

Requirement verbs are normative: **MUST** (the orchestrator rejects the document or aborts the stage), **SHOULD** (supported and recommended; deviation is legal but degrades a guarantee), **MAY** (optional capability). Option paths are written `section.subsection.key` and are relative to the document root unless prefixed with `profiles.<name>.` — every section in this manual is legal inside a profile overlay unless explicitly marked *root-only*.

Type notation follows §4: `int`, `tristate`, `list<enum>`, `map<string,datapoint>`, `ref<service>`. A trailing `?` means nullable. `‖` separates mutually exclusive alternatives.

Samples are **fragments intended to be pasted into a real document**, not toys. Each section carries at least two samples exercising different capabilities; long sections carry more. Where a sample depends on another section, the dependency is named in a preceding line.

### 0.3 Manual map

| Part | Contents |
|---|---|
| **I (this)** | Factory model, document anatomy, `meta`, parameter/type system, `profiles`/labels, `sources` & verification |
| II | `kconfig` (fragments, packs, menuconfig round-trip), `build`, `modules`, `runtime` lanes |
| III | `services`, `connections`, `datapoints`, `components`, `containers`, table bindings |
| IV | `cipher`/gcgen sealing, `jit` (eBPF/sched_ext), `publish` (gen_webserver/CXScript), `image` handoff, `artifacts`/signing |
| V | CLI reference, hooks, lint/plan/diff, error catalog, recipes, reference tables |

---

## 1. The factory model

### 1.1 What gen_kernel is

`gen_kernel` is a **build factory**, not a build script. You describe a machine class and an intended workload declaratively; the orchestrator resolves that description into a verified kernel tree, a deterministic configuration, a compiled kernel and module set, a set of generated data services and sealed components, and finally a **signed kernel bundle** that `gen_desktop`'s image stage consumes. Nothing in the document is a shell command. Every imperative action is the *consequence* of a declared fact, which is what makes the output reproducible and auditable.

The unit of work is the **document** (one YAML file plus its imports). The unit of output is the **bundle**. The unit of reuse is the **pack** (a named, versioned bundle of Kconfig fragments, service definitions, and datapoint templates). A document that produces two bundles does so by *fan-out* (§4.7), not by duplication.

### 1.2 Stage graph

Stages are named, individually invocable, and idempotent. Each records a state digest under `work/state/` so re-running the pipeline skips work whose inputs have not changed.

| Stage | Consumes | Produces | Notes |
|---|---|---|---|
| `resolve` | document, imports, labels, facts | effective document, `plan.json` | pure; no network, no writes outside `state/` |
| `fetch` | `sources` | `work/dl/` artifacts | network; honors offline cache |
| `verify` | `work/dl/`, keyring | verification report | PGP/hash; **gate** — later stages refuse unverified inputs |
| `patch` | verified tree, `patches` | `work/src/<tree>/` | ordered series, conflict = hard failure |
| `configure` | `kconfig` fragments/packs | `.config`, `config.report.yaml` | dependency closure + assertion checks |
| `build` | `work/src`, `.config`, `build` | `vmlinuz`, modules, `System.map`, dtbs | matrix-capable |
| `modules` | module set, `modules` | signed modules, initramfs | signing keys from `cipher` |
| `codegen` | `components`, `containers` | C++ sources, cppux plugins, tables | delegates to `gc_codegen.py` |
| `compose` | `services`, `connections`, `datapoints` | service manifests, supervisor units | delegates to `gen_data_component` |
| `seal` | `cipher`, artifacts | `.gc` sealed components | delegates to `gcgen` |
| `publish` | `publish`, tables | gen_webserver container definition | CXScript handlers stored in tables |
| `bundle` | all of the above | `kernel.gkb` + detached signature | the contract artifact |
| `image` | `kernel.gkb` | handoff to `gen_desktop` | gen_kernel does **not** build the disk image |

`gen_kernel.py all` runs the graph in dependency order. `--from`/`--to` bound it. `--only` runs a single stage and **fails** if its inputs are not already satisfied, rather than silently running prerequisites — this is deliberate, so CI can prove cache correctness.

### 1.3 Work directory layout

```
work/
  dl/            # downloaded tarballs, git mirrors, signatures (content-addressed)
  src/           # extracted + patched trees, one dir per source id
  obj/           # out-of-tree build dirs: obj/<profile>/<arch>/<variant>/
  out/
    bundle/<id>/<version>/<arch>/kernel.gkb
    reports/     # config.report.yaml, verify.report.yaml, plan.json, sbom.spdx.json
    tables/      # GenContainer table payloads handed to codegen/publish
  state/         # per-stage digests, lockfiles
  cache/         # ccache, kconfig pack cache, toolchain cache
  keys/          # public keyring only; private keys never live here
  logs/          # structured stage logs (JSONL) + human transcripts
```

`work/` is disposable. Deleting it MUST NOT change the produced bundle byte-for-byte, given the same document, the same pinned sources, and the same `SOURCE_DATE_EPOCH`. If it does, that is a reproducibility bug and `gen_kernel.py diff` (§V) is the tool for locating it.

### 1.4 The bundle contract

A `.gkb` is a deterministic archive with a fixed member order:

```
manifest.yaml          # identity, labels, provenance, stage digests, schema version
vmlinuz                # or Image/bzImage per arch
config                 # the exact .config used
System.map
modules/               # signed .ko tree, depmod metadata
dtbs/                  # optional
initramfs.img          # optional, per modules.initramfs
runtime/               # lane payloads (JVM/LLVM/MSIL) if runtime.lanes enabled
services/              # composed service manifests + generated units
tables/                # GenContainer table payloads
components/            # sealed .gc components
sbom.spdx.json
provenance.json        # in-toto style statements
sig/bundle.sig         # detached signature over manifest+members
sig/signer.pem
```

`gen_desktop`'s image stage accepts it as `--kernel-bundle <path>` and treats `manifest.yaml` as authoritative for bootloader entries, module loading policy, and service enablement. **Never** hand-edit a bundle; regenerate it. The signature covers the manifest, so an edited member invalidates the bundle rather than producing a subtly wrong machine.

---

## 2. Document anatomy

### 2.1 Root keys

| Key | Cardinality | Purpose |
|---|---|---|
| `schema` | required, scalar | schema identifier, exactly `genkernel/v1` |
| `meta` | required | identity, provenance, channel (§3) |
| `imports` | optional list | pull in packs and other documents (§2.3) |
| `params` | optional map | typed inputs to the document (§4) |
| `vars` | optional map | derived, non-overridable expressions (§4.4) |
| `defaults` | optional map | section-level default overlays (§4.5) |
| `profiles` | optional map | label-selected overlays (§5) |
| `select` | optional | how profiles are chosen and merged (§5.3) |
| `sources` | required map | acquisition + verification (§6) |
| `patches` | optional list | ordered patch series (§6.6) |
| `kconfig` | required | configuration assembly (Part II) |
| `build` | required | toolchain and compile policy (Part II) |
| `modules` | optional | module signing/initramfs (Part II) |
| `runtime` | optional | managed-runtime lanes (Part II) |
| `services` | optional list | data-component services (Part III) |
| `connections` | optional map | transports (Part III) |
| `datapoints` | optional map | typed data points (Part III) |
| `components` | optional list | generated C++/cppux components (Part III) |
| `containers` | optional map | GenContainer facades (Part III) |
| `cipher` | optional | sealing, suites, key custody (Part IV) |
| `jit` | optional | eBPF/sched_ext policy layer (Part IV) |
| `publish` | optional | gen_webserver hybrid container (Part IV) |
| `image` | required | handoff contract to gen_desktop (Part IV) |
| `artifacts` | optional | retention, naming, attestation (Part IV) |
| `hooks` | optional | lifecycle callbacks (Part V) |
| `policies` | optional | guardrails and denials (Part V) |

**`schema`** is a literal, not a range. The orchestrator refuses unknown majors and refuses unknown minors with a warning unless `policies.schema_compat` relaxes it. This exists so a document written for a future orchestrator fails loudly at `resolve` instead of silently dropping a section it doesn't understand.

**Unknown keys are errors.** Any unrecognized key at any depth aborts `resolve` with exit code 2 and a path-qualified message. If you need to carry private metadata (ticket IDs, review notes, vendor annotations), use keys prefixed `x-`; these are preserved verbatim into `manifest.yaml` under `annotations` and are otherwise ignored. This is the only escape hatch, and it is intentionally ugly so it doesn't become a dumping ground.

### 2.2 Merge semantics

Three merge operations exist and they behave differently — confusing them is the most common source of "my option didn't take effect."

- **Maps merge deep.** A profile's `build.flags` adds to or replaces individual keys of the base `build.flags`; keys not mentioned survive.
- **Lists replace by default.** A profile's `kconfig.fragments` *replaces* the base list. This is deliberate: fragment order is semantically meaningful, and silently appending would make ordering unpredictable. Use the explicit forms `fragments.append`, `fragments.prepend`, `fragments.remove` when you want list surgery.
- **Named lists merge by `id`.** `services`, `components`, and `patches` are lists of objects each carrying a unique `id`. These merge *by identity*: a profile entry with `id: telemetry` overlays the base entry with the same id rather than creating a duplicate. Set `state: absent` on an overlay entry to delete it.

Scalar `null` is meaningful: it **clears** an inherited value. Omitting a key inherits it. If you want to unset a boolean you inherited as `true`, write `key: null`, not `key: false`, when the distinction between "off" and "unspecified" matters to a downstream default.

### 2.3 `imports`

Imports bring in reusable material — Kconfig packs, service templates, datapoint dictionaries, cipher suites — from local paths, sibling project directories, or pinned remote archives.

```yaml
imports:
  - pack: kconfig/hardened-base
    version: "2.4.1"
    as: hard
  - pack: services/telemetry-standard
    version: "1.9.0"
    as: tel
  - path: ../gen_desktop/packs/cppux-abi.yaml     # cross-project contract
    as: cppux
    expose: [params, datapoints]
  - url: https://dist.internal/packs/edge-rt-3.2.gkp
    sha256: "9f2c…e1"
    as: rt
    namespace: rt
```

**`pack` / `path` / `url`** are mutually exclusive selectors. `pack` resolves against the pack search path (`$GENKERNEL_PACKS`, `work/cache/packs`, then the built-in library) and MUST be accompanied by `version`, which accepts an exact version or a caret range; ranges are resolved once and *locked* into `state/imports.lock` so subsequent runs are reproducible even if the registry moves. `path` is for in-repo and sibling-project contracts and is resolved relative to the importing document, not the CWD. `url` MUST carry `sha256` (or a `verify` block, §6.4); an unverified remote import is a hard error under the default policy.

**`as`** names the import for reference (`${hard.params.x}`, `pack: hard/sched-full`). **`namespace`** additionally prefixes every definition the import contributes, so two packs that both define a service `telemetry` can coexist as `rt.telemetry` and `tel.telemetry`. **`expose`** restricts which sections the import may contribute; by default an imported *pack* contributes only `kconfig`, `datapoints`, and `services`, whereas an imported *document* contributes nothing unless you list it. This prevents a shared pack from quietly rewriting your `build` or `cipher` sections.

**`with`** passes parameters into the import (`with: { target_hz: 1000 }`), and is the correct way to specialize a pack. Editing a cached pack is not supported and will be detected by digest.

### 2.4 Interpolation namespaces

`${…}` expressions are evaluated at `resolve`, after params and labels, before any stage runs. They are **not** shell — no command substitution, no globbing, no environment leakage beyond the explicit `env` namespace.

| Namespace | Example | Notes |
|---|---|---|
| `param` | `${param.target_arch}` | typed, validated value |
| `var` | `${var.objdir}` | derived, memoized |
| `env` | `${env.HOME}` | must be declared in `policies.env_allow` |
| `fact` | `${fact.cpu.cores}`, `${fact.mem.total}` | probed build-host facts |
| `label` | `${label.use.gaming}` | resolved label set (§5) |
| `meta` | `${meta.version}` | document identity |
| `source` | `${source.linux.version}` | resolved source versions |
| `artifact` | `${artifact.kernel.dirname}` | stage outputs, late-bound |
| `secret` | `${secret.module_signing_key}` | reference only; never inlined into logs |
| `pack` | `${hard.param.default_hz}` | imported values |

Functions are a small closed set: `default(x, y)`, `join(list, sep)`, `upper`/`lower`, `basename`/`dirname`, `semver_major`, `cpu_count()`, `if(cond, a, b)`, `hash(alg, x)`, `fmt(template, …)`. Anything else is a validation error. Late-bound namespaces (`artifact`) may only appear in sections that run after the producing stage; using `${artifact.kernel.dirname}` in `sources` is rejected with a cycle diagnostic.

### 2.5 Minimal complete skeleton

```yaml
schema: genkernel/v1

meta:
  id: wk-main
  version: 6.12.8-gk1
  channel: stable

params:
  target_arch: { type: arch, default: x86_64 }

sources:
  linux:
    kind: kernel-tarball
    version: 6.12.8
    verify: { pgp: { keyring: keys/kernel-developers.pgp } }

kconfig:
  base: defconfig
  fragments: [pack:hardened-base/core]

build:
  toolchain: gcc
  jobs: "${cpu_count()}"

image:
  handoff: gen_desktop
  bundle_id: "${meta.id}"
```

Everything else in this manual is an elaboration of that shape.

---

## 3. `meta` — identity, provenance, channel

`meta` is the only section that is copied verbatim into every artifact, log line, and downstream manifest. It is the join key across the whole factory: `gen_desktop` records `meta.id` in the desktop definition it builds, `gen_container` stamps it into table provenance columns, and `gcgen` binds sealed components to it so a component cannot be replayed into a different product.

```yaml
meta:
  id: wk-main
  name: "Workstation Kernel — Main"
  version: 6.12.8-gk1
  revision: 3
  description: >
    Low-latency workstation kernel for the cppux desktop shell, with the
    telemetry service lane and CNSA 2.0 sealed components.
  maintainer: { name: "A. Matarazzo", email: "builds@amatarazzo.consulting" }
  license: GPL-2.0-only
  channel: stable
  maturity: production
  labels: [hw/x86_64, hw/gpu-amdgpu, use/desktop, use/gaming, sec/cnsa2]
  upstream: { series: "6.12", abi: "6.12.x" }
  annotations:
    x-ticket: "GK-412"
    x-reviewed-by: "platform-board"
  provenance:
    epoch: 1767225600
    builder_id: "ci-runner-04"
    reproducibility: strict
```

**`id`** is the machine-readable identity and MUST match `[a-z][a-z0-9-]{2,40}`. It becomes a path component in `out/bundle/`, a systemd unit prefix, a GenContainer table namespace, and the `--kernel-bundle` selector in `gen_desktop`. Choose it once and treat it as permanent; renaming an `id` orphans every downstream reference. **`name`** is the human label shown in boot menus and the cppux about panel; it is free text and MAY be localized via `name.i18n`.

**`version`** is the *product* version, not the kernel version. The recommended form is `<kernel-version>-gk<revision>` so a reader can recover both from a bundle filename, but the orchestrator only requires valid semver-ish syntax with an optional suffix. **`revision`** is an integer you bump for packaging-only changes (a fragment tweak, a service addition) that do not change `sources.linux.version`; it participates in the bundle digest and in `gen_desktop`'s upgrade ordering. **`upstream.series`** and **`upstream.abi`** declare the compatibility window used by `modules` when deciding whether an out-of-tree module may be reused from cache, and by `runtime` lanes when checking JNI/ABI symbol versions.

**`channel`** is an enum — `experimental`, `testing`, `stable`, `lts`, `frozen` — and is not decorative. It gates policy: `policies` may forbid `experimental` bundles from being signed with production keys, `publish` refuses to expose an `experimental` bundle on a public listener by default, and `artifacts.retention` defaults differ per channel. **`maturity`** (`prototype`‖`production`‖`deprecated`) is the *document's* own lifecycle, independent of channel; marking `deprecated` makes every run emit a warning and stamps the bundle so consumers can surface it.

**`labels`** here are the document's *declared* label set, which is intersected with profile selectors in §5. They are the primary mechanism for hardware/use-case targeting and are the field you will edit most often when cloning a document for a new machine class. **`maintainer`** and **`license`** flow into the SBOM and the signature certificate's subject annotation; `license` MUST be a valid SPDX expression because `gen_desktop` aggregates it across the whole image and refuses to emit an image with an unresolved license expression.

**`provenance.epoch`** pins `SOURCE_DATE_EPOCH` for the entire pipeline. If omitted, the orchestrator uses the last commit time of the document when run inside a git work tree, and **fails** in `reproducibility: strict` mode when run outside one — an unpinned clock is the single most common cause of non-reproducible kernels. **`provenance.builder_id`** is recorded but MUST NOT influence output; it exists for audit. **`provenance.reproducibility`** is `strict`‖`best-effort`‖`off`: `strict` additionally normalizes file modes, sorts archive members, strips build paths via `-fmacro-prefix-map`, and refuses to proceed if any enabled feature is known to embed a timestamp (it will name the feature and suggest the fragment that disables it).

> **Common pitfall.** Setting `meta.version` to the kernel version and then bumping the kernel source without bumping `revision` produces two different bundles with the same identity. `gen_kernel.py lint` flags this as `GK-META-002` when `state/` shows a prior bundle with a matching version but a different digest.

---

## 4. `params`, `vars`, `defaults` — the parameter type system

This is the largest section in the manual because the type system is what makes the rest of the document declarative. Every option in every other section is ultimately typed by the machinery described here, and understanding it removes most of the guesswork from writing documents.

### 4.1 Declaration forms

A parameter has a short form and a long form. The short form is a bare default whose type is inferred; the long form is an object with `type` and modifiers.

```yaml
params:
  target_arch: x86_64                      # short: inferred enum<arch>, default x86_64
  hz: 1000                                 # short: inferred int
  preempt: { type: tristate, default: y }  # long
  build_variant:
    type: enum
    choices: [generic, latency, throughput, hardened]
    default: latency
    doc: "Scheduling and hardening bias for this machine class."
```

**Inference is deliberately conservative.** A bare scalar infers `string`, `int`, `float`, or `bool` only; anything that looks like a path, URL, version, or duration infers `string` and MUST be given an explicit type to get validation. Inference never guesses `enum`. The short form is appropriate for internal knobs; anything a human or CI operator is expected to set on the command line SHOULD use the long form with `doc`, because `gen_kernel.py show --params` renders that documentation as the operator-facing help text.

**`type`** selects a validator and a coercion rule (§4.2). **`default`** is the value used when nothing overrides it; a parameter with no `default` and `required: true` MUST be supplied by a profile, an import `with:`, or `--set`. **`required`** defaults to `true` when there is no default and `false` otherwise, which means "declare a default or be forced to supply it" — there is no silently-null parameter.

### 4.2 Type catalog

Types come in five families. Each family shares coercion and validation behavior, described in prose after the table.

#### Scalars and quantities

| Type | Accepts | Coercion / validation |
|---|---|---|
| `string` | any scalar | stringified; `pattern` optional |
| `text` | multiline string | preserved verbatim, no folding |
| `bool` | `true/false`, `yes/no`, `on/off`, `1/0` | normalized to YAML bool |
| `int` | integer, `"0x1f"`, `"0b1010"` | `min`/`max`, `multiple_of` |
| `float` | number | `min`/`max`, `precision` |
| `hex` | `"0x…"` | normalized lowercase, width via `width` |
| `percent` | `0–100`, `"85%"` | normalized to float 0–100 |
| `bytesize` | `"2G"`, `"512MiB"`, `4096` | normalized to integer bytes |
| `duration` | `"90s"`, `"5m"`, `"1h30m"` | normalized to integer milliseconds |
| `cpuset` | `"0-7,16-23"`, `"all"` | expanded to sorted core list, validated against `fact.cpu` |
| `numa` | `"node0"`, `"0,1"` | validated against `fact.numa` |

Quantity types (`bytesize`, `duration`, `percent`, `cpuset`) exist so that documents read like intent rather than arithmetic. A `duration` written `"5m"` is stored as `300000` and rendered back as `5m` in reports; you MAY compare and interpolate it as a number, and the unit suffix is mandatory for anything above bare seconds to avoid the classic "is this ms or s" defect. `bytesize` distinguishes SI (`2G` = 2 000 000 000) from binary (`2GiB` = 2 147 483 648) and rejects a bare `2G` where a Kconfig symbol expects KiB — the target option declares its expected unit and the coercion converts rather than guessing. `cpuset` is validated against the *build host* only when the parameter is used for `build.jobs`/affinity; when used for a *target* machine's kernel command line, set `validate_against: none` so a 128-core server document can be authored on a laptop.

#### Kernel-domain types

| Type | Accepts | Notes |
|---|---|---|
| `tristate` | `y`, `m`, `n` (and bool aliases) | `true→y`, `false→n`; `m` is distinct |
| `kconfig_symbol` | `CONFIG_*` | validated to exist in the resolved tree |
| `kconfig_expr` | `"(X86_64 && SMP) \|\| ARM64"` | dependency expression, parsed and checked |
| `arch` | `x86_64`, `arm64`, `riscv64`, `ppc64le`, `s390x`, `loongarch64` | maps to `ARCH=` and cross prefix |
| `toolchain` | `gcc`, `clang`, `clang-lto`, `gcc-plugin`, `lowl` | see Part II |
| `kernel_version` | `"6.12.8"`, `"6.12"`, `"6.x"` | series-aware comparison |
| `semver` / `semver_range` | `"2.4.1"`, `"^2.4"` | pack/import versioning |
| `compression` | `gzip`, `xz`, `zstd`, `lz4`, `lzo`, `none` | with `level` modifier |
| `hash_alg` | `sha256`, `sha384`, `sha512`, `blake3` | policy-filtered (§IV) |

**`tristate` is not a boolean** and this distinction is load-bearing. `y` builds into the kernel image, `m` produces a loadable module, `n` omits the code entirely. A profile that "turns off" a driver with `false` gets `n`, which also removes it from the module set and can break an initramfs that expected to load it; if you meant "not built in, but available," write `m`. The orchestrator will not silently downgrade `y` to `m` to satisfy a dependency — it reports the conflict in `config.report.yaml` and fails the `configure` stage unless `kconfig.conflict_policy` permits downgrade (Part II).

**`kconfig_symbol`** and **`kconfig_expr`** are checked against the *actual* Kconfig database of the resolved source tree, not a static list. This means a typo like `CONFIG_SCHED_EXT` (missing suffix) is caught at `resolve`/`configure` with a "did you mean" suggestion, and a fragment that asserts a symbol unavailable in the pinned series fails before a forty-minute build. Expressions support `&&`, `||`, `!`, parentheses, and the tristate constants; they are used in fragment `when:` guards and in `kconfig.assert`.

#### Addresses, identifiers, paths

| Type | Accepts | Notes |
|---|---|---|
| `path` | relative or absolute | normalized; `must_exist`, `base` modifiers |
| `dir` / `file` | as `path` | kind-checked |
| `glob` | `"fragments/*.cfg"` | expanded at resolve, sorted for determinism |
| `url` | `https://`, `http://`, `file://`, `git+https://` | scheme allowlist via policy |
| `uri` | any scheme incl. `unix:`, `vsock:`, `mapdb:` | transport-typed (Part III) |
| `hostname` / `email` / `uuid` | RFC forms | syntax-validated |
| `ip` / `cidr` / `port` / `mac` | network forms | v4/v6 aware; `port` 1–65535 |
| `keyid` | PGP fingerprint, 40 hex (v4) or 64 hex (v6) | normalized, spaces stripped |
| `algo` | suite id, e.g. `aes256-gcm`, `ml-kem-1024` | validated against `cipher.suite` |
| `cron` | 5- or 6-field expression | next-fire preview in `show` |
| `date` / `datetime` | ISO-8601 | timezone required for `datetime` |
| `regex` | ECMA-262 subset | compiled at resolve; ReDoS-guarded |

**`path`** deserves care because it is where documents accidentally become non-portable. Relative paths resolve against the **document's directory**, never the CWD, and the `base` modifier can retarget that to `work`, `repo`, or `out`. Absolute paths are permitted but `policies.portable` (default `true` in `channel: stable` and above) rejects absolute paths outside `work/` and the declared `sources` roots, which is what allows the same document to build on a developer machine and in CI. `must_exist: true` converts a missing file into a `resolve` error instead of a late build failure — use it for anything you author by hand (custom fragments, keyrings, CXScript sources) and leave it off for anything a stage produces.

**`glob`** expansion is sorted lexicographically and recorded in `plan.json`, so adding a file to a globbed directory changes the plan digest and correctly invalidates caches. An empty glob is an error by default (`allow_empty: false`); this catches the very common "I moved the fragments directory and now the kernel silently has no hardening" failure.

#### References (typed links between sections)

| Type | Points at | Resolved to |
|---|---|---|
| `ref<service>` | `services[].id` | service handle + ABI endpoint |
| `ref<connection>` | `connections.<name>` | transport descriptor |
| `ref<datapoint>` | `datapoints.<name>` | typed point descriptor |
| `ref<component>` | `components[].id` | generated component + plugin ABI |
| `ref<container>` | `containers.<name>` | GenContainer facade handle |
| `ref<table>` | `containers.*.tables.<name>` | table schema handle |
| `ref<source>` | `sources.<id>` | verified artifact path |
| `ref<artifact>` | stage output name | late-bound path |
| `ref<secret>` | key custody alias | opaque handle, never a value |
| `ref<profile>` | `profiles.<name>` | label set |
| `ref<pack>` | imported pack | namespaced definition set |

Reference types are the backbone of the "connections and data points" machinery. A `ref` is validated at `resolve` for **existence**, **kind**, and **direction**: pointing a service's `expose` at a datapoint declared `direction: in` is an error, as is pointing a `publish` route at a table that no container defines. Because references are checked before any stage runs, you get a complete wiring diagram in `plan.json` and a graph visualization from `gen_kernel.py show --graph` — this is the fastest way to understand an unfamiliar document. Dangling references produce `GK-REF-001` with the full path and the nearest valid candidates.

`ref<secret>` is special: it never resolves to a value in the effective document, only to a handle. Attempting to interpolate a secret into a `string`-typed field, a log message, or an artifact name is a policy denial (exit 13), not a warning. Secrets reach `gcgen` and the signing stages through the handle mechanism described in Part IV.

#### Composites and generics

| Type | Form | Notes |
|---|---|---|
| `list<T>` | `[a, b]` | homogeneous; `min_items`/`max_items`/`unique` |
| `map<K,V>` | `{k: v}` | `K` must be `string` or `enum`; `key_pattern` |
| `struct` | object with `fields:` | nested typed schema, closed by default |
| `oneof` | `{discriminator: k, variants: {…}}` | tagged union |
| `matrix` | `{axes: {…}, exclude: […], include: […]}` | fan-out (§4.7) |
| `labelset` | `[hw/x86_64, use/desktop]` | §5 grammar |
| `selector` | `"use/desktop && !use/kiosk"` | §5.3 algebra |
| `any` | anything | **discouraged**; disables validation |

**`struct`** lets you define your own parameter shapes — a `disk_layout`, a `tls_identity`, a `numa_policy` — and reuse them across documents via imports. Fields are typed recursively and the struct is *closed*: unknown fields error unless you set `open: true`, which is the right choice only for pass-through blobs handed to another program (for example a cppux plugin's free-form settings table). **`oneof`** models genuinely exclusive choices, such as a connection that is either `unix` or `tls` with different fields each; the discriminator is a real field in the value, so downstream consumers can switch on it without re-parsing YAML.

**`list<T>` homogeneity is enforced**, including for lists of refs, which is why `expose: [datapoints.a, datapoints.b]` cannot accidentally contain a service id. **`unique`** defaults to `true` for lists of refs and `false` for lists of scalars — duplicate fragment entries are meaningful (last-wins ordering) while duplicate service exposures are a bug.

### 4.3 Modifiers

Modifiers are keys alongside `type` in the long form. They apply to the *parameter*, and several also apply to `struct` fields.

```yaml
params:
  hz:
    type: int
    default: 1000
    choices: [100, 250, 300, 1000]
    doc: "Timer tick rate. 1000 for latency-biased desktops."
    since: "1.2"
  cmdline_extra:
    type: text
    default: ""
    nullable: true
    scope: profile
  module_key:
    type: ref<secret>
    required: true
    sensitive: true
    scope: document
  panel_refresh:
    type: int
    default: 120
    min: 48
    max: 360
    unit: Hz
    when: "label.use.gaming"
```

**`doc`** is operator-facing documentation, surfaced by `show --params` and included in the bundle manifest so an operator inspecting a machine can see what its knobs meant. Write it for the person who will run the build at 2 a.m., not for yourself. **`since`** / **`deprecated`** carry schema-evolution metadata; a deprecated parameter still works but emits `GK-PARAM-010` naming its replacement, and `policies.strict_deprecations` can turn that into an error for `channel: stable` and above.

**`choices`** restricts to an explicit set and is legal on any scalar type, not just `enum` — the `hz` example above is an `int` with four legal values, which gives you numeric arithmetic *and* a closed set. **`min`/`max`** are inclusive bounds; **`multiple_of`** catches things like "initramfs size must be a multiple of 4 KiB." **`pattern`** applies a `regex` to string-ish types after coercion, so it validates the *normalized* form (a `bytesize` pattern would match `"2147483648"`, not `"2GiB"` — a subtlety worth remembering).

**`nullable`** permits an explicit `null` even when `required: true`, which is how you express "this must be consciously decided, and 'unset' is a valid decision." **`const`** freezes a value so no profile or CLI override can change it; use it for facts that must not drift, such as the kernel series a sealed component was audited against. **`unit`** is display metadata that also enables unit-aware coercion when a bare number is supplied.

**`scope`** controls who may set the parameter: `document` (only this file), `profile` (profiles and imports may override, CLI may not), `operator` (CLI may override), `any` (default). Scope is a safety mechanism, not a convenience — marking your hardening level `scope: document` prevents an operator from accidentally shipping an unhardened build with `--set hardening=none`. **`sensitive`** marks a value for log redaction and manifest omission; it is implied by `ref<secret>` and SHOULD be set explicitly on things like internal hostnames or license keys.

**`when`** is a conditional guard evaluated against labels, facts, and other params. A parameter whose `when` is false is *absent*, not defaulted — referencing it elsewhere then produces a clear "parameter not active under current labels" error rather than a mysterious default. This is how a single document supports both an AMD and an NVIDIA machine class without either branch polluting the other. **`env`** binds a fallback environment variable name (subject to `policies.env_allow`), and **`cli`** sets the operator-facing flag name when the default `--set` form is too clumsy for a frequently-used knob.

### 4.4 `vars` — derived values

`vars` are computed, memoized, and **not overridable**. They exist to name a derived fact once so the rest of the document reads cleanly.

```yaml
vars:
  objdir:    "work/obj/${label.hw.arch}/${param.build_variant}"
  kver:      "${source.linux.version}"
  krel:      "${var.kver}-gk${meta.revision}-${param.build_variant}"
  cross:     "${if(param.target_arch == 'arm64', 'aarch64-linux-gnu-', '')}"
  jobcount:  "${min(cpu_count(), 32)}"
  suite:     "${if(label.sec.cnsa2, 'cnsa2', 'cnsa1')}"
```

Vars are evaluated lazily in dependency order; a cycle is a `resolve` error with the cycle printed. Because they cannot be overridden, a var is the right place for anything that must stay *consistent* across sections — the classic bug being a `build.localversion` and an `image.boot_entry` that compute the same string slightly differently and produce an unbootable entry. Compute it once as `var.krel` and reference it in both.

`vars` MAY reference `artifact` (late-bound) but then become late-bound themselves, and the orchestrator will tell you which sections can no longer use them. Keep a clean split: early vars for paths and identity, late vars only inside `artifacts`, `publish`, and `image`.

### 4.5 `defaults` and the precedence ladder

`defaults` supplies section-level overlays applied *before* profile overlays. It is the place to express "in this document, all services use this supervisor policy" without repeating it.

```yaml
defaults:
  services:
    restart: on-failure
    restart_delay: 2s
    sandbox: strict
    log: journal
  connections:
    tls: { min_version: "1.3", verify: strict }
  datapoints:
    retention: 30d
    persistence: mapdb
```

The full precedence ladder, highest first:

1. CLI `--set` / `--params-file` (only for `scope: operator|any`)
2. Active profile overlays, in `select.order` sequence (§5.3)
3. Import `with:` arguments (into the imported document only)
4. The document's own explicit values
5. `defaults` overlays
6. Imported pack defaults
7. Schema built-in defaults

Two rules follow from this that surprise people. First, **a profile beats an explicit document value** — profiles are the specialization mechanism, so writing `build.jobs: 8` at root and `build.jobs: 64` in a profile gives 64 when that profile is active. If you want a value that profiles cannot change, use `const` on a param and reference it, or set `policies.lock` on the option path. Second, **`defaults` beats pack defaults but loses to everything you wrote**, which is exactly what you want when specializing a shared pack.

`gen_kernel.py show --effective --origin` prints the effective document with the winning source annotated on every leaf. When an option "isn't taking effect," this command answers it in one step and should be your first reflex.

### 4.6 Secrets

Secrets are declared as custody aliases, never as values.

```yaml
params:
  module_signing_key: { type: ref<secret>, required: true, scope: document }
  bundle_signing_key: { type: ref<secret>, required: true, scope: document }

policies:
  secrets:
    providers: [pkcs11, file, agent]
    file: { root: /etc/genkernel/keys, mode: "0600" }
    pkcs11: { module: /usr/lib/softhsm/libsofthsm2.so, token: "gk-prod" }
    deny_inline: true
```

The parameter's *value* in the document is an alias string such as `pkcs11:token=gk-prod;object=module-sign;type=private`. The orchestrator resolves the alias to a provider handle at the stage that needs it and passes the handle — not key material — to `gcgen` and the signing helpers. `deny_inline: true` (the default) rejects any document that contains a literal PEM block, a `-----BEGIN` marker, or a high-entropy string in a `sensitive` field, which keeps keys out of git and out of `plan.json`. Part IV covers rotation, threshold custody, and the CNSA suite constraints that apply to these keys.

### 4.7 `matrix` — fan-out

A matrix parameter turns one document into several bundles. It is the supported way to build "the same OS for four machine classes."

```yaml
params:
  target:
    type: matrix
    axes:
      arch:    [x86_64, arm64]
      variant: [latency, throughput]
      sec:     [cnsa1, cnsa2]
    exclude:
      - { arch: arm64, variant: throughput, sec: cnsa2 }
    include:
      - { arch: riscv64, variant: latency, sec: cnsa1, experimental: true }
```

Each surviving combination becomes an independent build with its own `obj/` directory, its own label augmentation (`hw/<arch>`, `use/<variant>`, `sec/<sec>` are injected into the label set), its own bundle id suffix, and its own state digest. Stages that are combination-independent (`fetch`, `verify`) run **once** and are shared; `configure` onward fan out. `build.jobs` is divided across concurrent combinations by `build.matrix_parallel` so you do not accidentally start 8 × 64 compile jobs.

Exclusions are evaluated before inclusions, and `include` entries may add axes values not present in `axes` (as with `riscv64` above) — this is how you carry one odd experimental target without polluting the main grid. `gen_kernel.py plan --matrix` prints the grid with estimated cost per cell, which is the right thing to review before committing a document that will run in CI.

### 4.8 Samples

**A. Machine-class knob set with guards and scopes**

```yaml
params:
  build_variant:
    type: enum
    choices: [generic, latency, throughput, hardened]
    default: latency
    scope: operator
    cli: variant
    doc: "Bias for scheduler, preemption, and hardening fragments."
  hz:
    type: int
    choices: [100, 250, 300, 1000]
    default: "${if(param.build_variant == 'latency', 1000, 250)}"
  gpu:
    type: enum
    choices: [amdgpu, i915, xe, nouveau, nvidia-oot, none]
    default: amdgpu
    doc: "Primary DRM driver. nvidia-oot pulls an out-of-tree module."
  nvidia_series:
    type: string
    pattern: "^[0-9]{3}(\\.[0-9]{2})?$"
    when: "param.gpu == 'nvidia-oot'"
    required: true
  zswap_size:
    type: bytesize
    default: 4GiB
    max: 32GiB
    unit: bytes
  console:
    type: oneof
    discriminator: kind
    variants:
      tty:  { fields: { device: { type: string, default: tty0 } } }
      serial: { fields: { port: { type: port, default: 115200 }, unit: { type: int, default: 0 } } }
    default: { kind: tty, device: tty0 }
```

**B. Reusable struct imported by several documents**

```yaml
params:
  storage:
    type: struct
    doc: "Target storage policy; consumed by kconfig, initramfs, and image handoff."
    fields:
      root_fs:     { type: enum, choices: [ext4, xfs, btrfs, f2fs], default: xfs }
      luks:        { type: bool, default: true }
      luks_cipher: { type: algo, default: aes256-xts, when: "param.storage.luks" }
      nvme_queues: { type: int, default: 8, min: 1, max: 64 }
      dm_integrity:{ type: tristate, default: n }
```

**C. Operator-supplied identity with a derived release string**

```yaml
params:
  product_suffix: { type: string, default: "", pattern: "^(-[a-z0-9]+)?$", scope: operator }
vars:
  krel: "${source.linux.version}-gk${meta.revision}${param.product_suffix}"
build:
  localversion: "${var.krel}"
image:
  boot_entry_title: "${meta.name} (${var.krel})"
```

---

## 5. `profiles` and labels — hardware and use-case targeting

Profiles are how one document family serves many machines. A profile is a **label selector plus an overlay**; when its selector matches the active label set, its overlay is merged into the document.

### 5.1 Label grammar

A label is `namespace/value`, lowercase, `[a-z0-9._-]` within each part. Namespaces are conventional but enforced by `policies.label_namespaces`:

| Namespace | Meaning | Examples |
|---|---|---|
| `hw/` | architecture and silicon | `hw/x86_64`, `hw/arm64`, `hw/gpu-amdgpu`, `hw/nvme`, `hw/rdma` |
| `use/` | workload intent | `use/desktop`, `use/gaming`, `use/server`, `use/kiosk`, `use/edge`, `use/build` |
| `sec/` | security posture | `sec/cnsa1`, `sec/cnsa2`, `sec/lockdown`, `sec/airgap` |
| `rt/` | timing posture | `rt/latency`, `rt/preempt-full`, `rt/throughput`, `rt/deterministic` |
| `ops/` | operational context | `ops/ci`, `ops/airgap`, `ops/reproducible`, `ops/debug` |
| `lane/` | managed runtime lanes | `lane/jvm`, `lane/llvm`, `lane/msil` |
| `form/` | physical form factor | `form/laptop`, `form/rack`, `form/sbc`, `form/handheld` |

Labels are **facts or intents, not options**. `hw/gpu-amdgpu` says "this machine has AMD graphics"; the *consequence* (`CONFIG_DRM_AMDGPU=y`, a firmware source, a datapoint for GPU temperature) is expressed in the profile overlay. Keeping facts and consequences separate is what lets you change the consequence globally by editing one pack instead of hunting through documents.

### 5.2 Declaring profiles

```yaml
profiles:
  base:
    abstract: true
    doc: "Common posture for every machine in this family."
    overlay:
      kconfig:
        fragments.append: [pack:hardened-base/core, fragments/telemetry.cfg]
      services:
        - id: telemetry
          state: present
      build:
        localversion: "${var.krel}"

  desktop-amd:
    extends: base
    match: "hw/x86_64 && hw/gpu-amdgpu && use/desktop"
    priority: 20
    overlay:
      kconfig:
        fragments.append: [fragments/amdgpu.cfg, fragments/preempt-latency.cfg]
        set:
          CONFIG_DRM_AMDGPU: y
          CONFIG_HZ: "${param.hz}"
      sources:
        firmware:
          kind: firmware-bundle
          version: "20251201"
          subsets: [amdgpu]
      datapoints:
        gpu_temp: { kind: gauge, unit: degC, bind: { connection: sysfs, path: "/sys/class/drm/card0/device/hwmon/*/temp1_input" } }

  gaming:
    extends: desktop-amd
    match: "use/gaming"
    priority: 30
    overlay:
      kconfig:
        set: { CONFIG_HZ: 1000, CONFIG_PREEMPT: y }
      jit:
        sched_ext: { program: scx_lavd, mode: gaming }
      services:
        - id: telemetry
          datapoints.sample_rate: 10Hz

  server:
    extends: base
    match: "use/server && !use/desktop"
    priority: 20
    overlay:
      kconfig:
        fragments.remove: [fragments/preempt-latency.cfg]
        set: { CONFIG_HZ: 250, CONFIG_PREEMPT_VOLUNTARY: y }
      jit: { sched_ext: { program: scx_rusty } }
      publish: { listeners: [internal] }
```

**`match`** is a selector expression (§5.3). **`abstract: true`** marks a profile that exists only to be extended and is never activated by matching — this is how you build a posture hierarchy without accidental activation. **`extends`** names one or more parents; the child's overlay is merged *after* the parents', so children win. Multiple parents are merged left-to-right, and a diamond (two parents sharing a grandparent) is resolved by topological order, not duplicated.

**`priority`** breaks ties between *unrelated* matching profiles: higher wins, and equal priorities that touch the same option path are a hard error (`GK-PROF-003`) rather than a silent last-writer-wins. This is intentional — ambiguous precedence in a kernel configuration is a safety problem. Give unrelated profiles distinct priorities, or make their overlays disjoint.

**`overlay`** may contain any root section except `schema` and `meta.id`. It follows §2.2 merge semantics, including the `.append`/`.prepend`/`.remove` list forms and `state: absent` for named-list deletion. **`doc`** appears in `show --profiles` output and in the bundle manifest's active-profile list, which is invaluable when debugging why a machine got a particular configuration.

**`facts_required`** lists fact probes the profile needs (`facts_required: [cpu.flags.avx512, dmi.chassis]`); if a probe is unavailable the profile is skipped with a warning rather than matching on stale data. **`conflicts`** names profiles that MUST NOT be simultaneously active — declaring `conflicts: [server]` on `gaming` turns an incoherent label set into a clear error at `resolve` instead of a kernel with contradictory scheduling policy.

### 5.3 `select` — choosing and ordering

```yaml
select:
  labels:
    from: [meta.labels, facts, cli]
    facts:
      hw/gpu-amdgpu: "fact.gpu.vendor == 'amd'"
      form/laptop:   "fact.dmi.chassis in ['laptop','notebook']"
  order: priority            # priority | explicit | declaration
  explicit: [base, desktop-amd, gaming]
  require_match: true
  allow_unknown_labels: false
```

**`labels.from`** declares the sources of the active label set and their precedence (later wins for conflicts, but labels are additive so conflicts are rare). `meta` contributes the declared set, `facts` contributes auto-detected labels, `cli` contributes `--label` additions and `--unlabel` removals, and `params` can contribute via a `labelset`-typed parameter. Auto-detection is **opt-in per label** through the `facts` map, so a build host's own GPU never accidentally labels a *target* document — an important guard when cross-building.

**Selector algebra** supports `&&`, `||`, `!`, parentheses, bare labels (`use/desktop`), namespace wildcards (`hw/*`), and value globs (`hw/gpu-*`). `any(...)` and `all(...)` are available for readability with long lists. A bare namespace (`hw`) is shorthand for `hw/*`.

**`order`** decides merge sequence. `priority` (default) sorts by the `priority` field; `declaration` uses document order, which is easier to reason about in small documents; `explicit` uses the `explicit` list and **ignores matching entirely** for the named profiles, which is the reproducible-build choice: CI pins the exact profile stack rather than relying on fact probes. `require_match: true` fails when no non-abstract profile matches, preventing the "I typo'd a label and got a bare defconfig" failure. `allow_unknown_labels: false` rejects labels outside the declared namespaces and the pack-contributed vocabulary.

### 5.4 Samples

**A. Laptop with power and thermal posture**

```yaml
profiles:
  laptop:
    extends: base
    match: "form/laptop && use/desktop"
    priority: 25
    overlay:
      kconfig:
        fragments.append: [fragments/power-topdown.cfg, fragments/wifi.cfg]
        set:
          CONFIG_CPU_FREQ_DEFAULT_GOV_SCHEDUTIL: y
          CONFIG_SUSPEND: y
          CONFIG_HZ: 300
      datapoints:
        battery_pct:  { kind: gauge, unit: "%", bind: { connection: sysfs, path: /sys/class/power_supply/BAT0/capacity } }
        pkg_temp:     { kind: gauge, unit: degC, deadband: 2 }
      services:
        - id: power-policy
          runtime: native
          requires: [connections.sysfs, datapoints.battery_pct]
          datapoints.expose: [battery_pct, pkg_temp]
      jit:
        sched_ext: { program: scx_bpfland, mode: powersave }
```

**B. Airgapped, frozen, reproducible build**

```yaml
profiles:
  airgap:
    match: "ops/airgap && sec/airgap"
    priority: 90
    conflicts: [gaming, server]
    overlay:
      sources:
        linux: { offline: true, cache: /srv/gk-mirror }
      imports: { remote_allowed: false }
      build:
        reproducibility: strict
        network: deny
      publish: { enabled: false }
      artifacts:
        retention: forever
        attest: true
      policies:
        secrets.providers: [pkcs11]
```

**C. Edge kiosk, read-only, minimal attack surface**

```yaml
profiles:
  kiosk:
    extends: base
    match: "use/kiosk || use/edge"
    priority: 40
    overlay:
      kconfig:
        fragments.append: [pack:minimal/core, fragments/ro-root.cfg]
        set:
          CONFIG_MODULES: n
          CONFIG_DEVTMPFS_MOUNT: y
          CONFIG_SECURITY_LOCKDOWN_LSM: y
      modules: { initramfs: { enabled: true, host_only: true } }
      services:
        - { id: telemetry, state: absent }
        - id: kiosk-shell
          runtime: cppux
          abi: cppux/v2
          restart: always
      image:
        rootfs: { readonly: true, overlay: tmpfs }
```

---

## 6. `sources` — acquisition and verification

`sources` declares every external input: the kernel tree, firmware, toolchains, out-of-tree modules, userspace component sources, and pack archives. Every entry is **pinned** and **verified**; the `verify` stage is a gate that no later stage may bypass.

### 6.1 Entry anatomy

```yaml
sources:
  linux:
    kind: kernel-tarball
    version: 6.12.8
    mirrors:
      - https://cdn.kernel.org/pub/linux/kernel/v6.x/
      - https://mirror.internal/kernel/v6.x/
    file: "linux-${source.linux.version}.tar.xz"
    compression: xz
    sha256: "b1a2…9c"
    verify:
      pgp:
        keyring: keys/kernel-developers.pgp
        signature: "linux-${source.linux.version}.tar.sign"
        detached: true
        signers:
          - "647F28654894E3BD457199BE38DBBDC86092693E"   # stable maintainer
        min_signatures: 1
        trust: strict
    unpack: { strip_components: 1, into: "work/src/linux-${source.linux.version}" }
    offline: false
    cache: work/dl
```

**`kind`** selects the acquisition driver: `kernel-tarball`, `kernel-git`, `git`, `tarball`, `file`, `firmware-bundle`, `toolchain`, `pack`, `oci-layer`, `local-tree`. The driver determines which of the remaining keys are legal, so `compression` on a `git` source is a validation error rather than a no-op. **`version`** is required for everything except `local-tree` and `file`; it is typed `kernel_version` for kernel kinds and `semver`/`string` otherwise, and it participates in the source digest.

**`mirrors`** is an ordered list of base URLs or paths. The orchestrator tries them in order with the retry policy from `policies.fetch`, and **the digest is checked against the artifact, not the mirror** — so an untrusted mirror can serve bytes but cannot serve *different* bytes. This is what makes it safe to list a fast local mirror first and the authoritative CDN second. `file://` and bare directory paths are legal mirrors, which is the whole mechanism behind airgapped builds.

**`sha256`** (or `sha384`/`sha512` per `policies.hash_alg`) pins the artifact. Under `sec/cnsa2` the policy requires `sha384` or stronger and will reject a `sha256`-only source. Omitting the hash is permitted **only** when `verify.pgp` is present with `trust: strict`, because a valid signature over the checksum file establishes the same binding; `policies.require_digest` (default `true` for `channel: stable`+) tightens this to "both, always."

### 6.2 Kernel from git

```yaml
sources:
  linux:
    kind: kernel-git
    repo: https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git
    ref: "v6.12.8"                  # tag, branch, or commit
    commit: "4f7c…a2"               # pin; required unless policies.allow_moving_ref
    depth: 1
    verify:
      git_tag:
        keyring: keys/kernel-developers.pgp
        require_signed_tag: true
        signers: ["647F…693E"]
    shallow_ok: true
    worktree: true
```

**`ref`** is the human intent; **`commit`** is the machine pin. A branch `ref` without a `commit` is a *moving target* and is rejected by default — the orchestrator will resolve it once, write the commit into `state/sources.lock`, and use the lock thereafter, but it will not silently follow the branch on the next run. `require_signed_tag: true` verifies the tag object's signature (not merely that the commit exists), which is the only meaningful verification for git acquisition; a signed tag plus a pinned commit is equivalent in assurance to a signed tarball.

**`depth`** and **`shallow_ok`** trade history for bandwidth. Shallow clones are fine for building but break `git describe`-based version strings and any patch series that needs ancestry; if `patches` uses `git format-patch`-style application or `build.localversion` uses `scripts/setlocalversion` with git metadata, set `shallow_ok: false`. **`worktree`** uses a shared object store with per-matrix-cell worktrees, which is a large win for fan-out builds (§4.7) because eight variants share one clone.

### 6.3 The keyring and trust policy

```yaml
sources:
  _keyring:
    kind: file
    path: keys/kernel-developers.pgp
    sha256: "77aa…31"

policies:
  verification:
    trust: strict            # strict | tofu | permissive
    keyring_sources: [document, pack]
    allow_keyserver: false
    expiry: warn             # warn | fail | ignore
    revocation: fail
    min_rsa_bits: 3072
    require_pqc_when: "label.sec.cnsa2"
```

**`trust: strict`** requires the signing key to be present in a *declared, digest-pinned* keyring, to be unexpired, unrevoked, and to satisfy the algorithm floor. **`tofu`** (trust-on-first-use) records a key on first successful build and fails on change — useful for internal component sources during development, never appropriate for `channel: stable`. **`permissive`** logs verification failures and continues; it exists for bisecting upstream breakage and is refused outright when `ops/reproducible` or `sec/*` labels are active.

**`allow_keyserver: false`** is the default and SHOULD stay false: fetching keys from a keyserver at build time makes the build depend on an unverifiable third party and breaks airgap. Import keys deliberately, commit the keyring, pin its digest. **`min_signatures`** on a source raises the bar for release-critical inputs (two independent maintainers, for example). **`signers`** is an allowlist of full fingerprints — short key IDs are rejected because they are collision-prone.

The `require_pqc_when` hook connects this section to `genetic_cipher`: under CNSA 2.0 posture, *bundle and component* signatures must use the PQC suites (ML-DSA-87), while upstream kernel tarball signatures remain RSA/ECDSA because that is what upstream publishes. The policy therefore applies PQC requirements to `cipher` and `artifacts` signing, and records the upstream signature algorithm in `provenance.json` as an accepted exception rather than failing the build. Part IV documents this split in full.

### 6.4 Other source kinds

```yaml
sources:
  firmware:
    kind: firmware-bundle
    version: "20251201"
    mirrors: ["https://cdn.kernel.org/pub/linux/kernel/firmware/"]
    sha256: "cc31…7a"
    subsets: [amdgpu, iwlwifi, rtl_nic]
    verify: { pgp: { keyring: keys/firmware.pgp, signature: "*.sign" } }

  toolchain-aarch64:
    kind: toolchain
    vendor: bootlin
    triple: aarch64-linux-gnu
    version: "2025.08-1"
    sha256: "18ef…04"
    install: work/cache/tc/aarch64

  nvidia:
    kind: git
    repo: https://github.com/NVIDIA/open-gpu-kernel-modules.git
    ref: "${param.nvidia_series}"
    commit: "9ab2…c7"
    license: MIT/GPL-2.0
    verify: { sha256_of_tree: "ee40…9b" }

  cppux-headers:
    kind: local-tree
    path: ../gen_desktop/include
    digest_mode: content
    expose_as: cppux

  cxscript-handlers:
    kind: file
    path: cx/handlers.cx
    sha256: "5d0b…12"
    verify: { signature: { file: cx/handlers.cx.sig, keyring: keys/internal.pgp } }
```

**`firmware-bundle`** understands `subsets`, which prunes the linux-firmware tree to just the directories your labels need. This is a significant image-size and licensing win: a kiosk with no wireless has no reason to carry 900 MB of firmware. Subset selection is validated against the enabled drivers in `config.report.yaml`, and a driver built `y`/`m` whose firmware subset was omitted produces a `configure`-stage warning with the exact missing paths.

**`toolchain`** entries are installed into `work/cache/tc/` and referenced by `build.toolchain_path`; declaring them as sources means the compiler itself is pinned and verified, which is a prerequisite for meaningful reproducibility. **`local-tree`** is the cross-project escape hatch for sibling repositories (`gen_desktop` headers, `genetic_cipher` headers, `lowl` runtime); `digest_mode: content` hashes the tree contents rather than requiring a git commit, so an uncommitted edit correctly invalidates the build. **`oci-layer`** pulls a layer from a registry by digest and is used for prebuilt managed-runtime payloads in `runtime.lanes`.

### 6.5 Offline and cache behavior

**`offline: true`** forbids all network access for that source and requires the artifact to already exist in `cache` (or a `file://` mirror). **`cache`** sets the download directory; content-addressed storage means two sources with the same digest share one file. `policies.fetch` controls retry counts, timeouts, concurrency, and whether a proxy may be used; under `ops/airgap` the policy engine forces `offline: true` on *every* source and rejects any `url` mirror, so an airgap document cannot accidentally reach the network because one entry forgot the flag.

`gen_kernel.py fetch --prefetch-all` populates the cache for the full matrix, including all profile-conditional sources, so a subsequent airgapped run has everything it needs. This two-phase pattern — prefetch online, build offline — is the recommended production workflow and is what makes bundle digests independent of network conditions.

### 6.6 `patches`

```yaml
patches:
  - id: sched-ext-backport
    file: patches/0001-sched_ext-backport.patch
    series: "6.12"
    when: "source.linux.version < '6.13'"
    sha256: "a11b…3f"
    apply: { method: git-am, strip: 1, fuzz: 0 }

  - id: local-branding
    file: patches/0100-branding.patch
    apply: { method: patch, strip: 1 }
    state: present

  - id: revert-experimental
    kind: revert
    commit: "7cd1…9e"
    when: "label.ops.reproducible"
```

Patches apply in **declaration order**, after profile merging, and each carries its own digest so a patch cannot change unnoticed. **`apply.method`** is `git-am` (preserves authorship and commit message, requires a git tree), `patch` (POSIX patch, works on tarball trees), or `git-apply`. **`fuzz: 0`** is the default and SHOULD stay zero: a fuzzed patch is a silently mis-applied patch, and in a kernel that is a correctness hazard. **`strip`** is the usual `-p` level. **`when`** guards let one document span series, and **`series`** documents the intended compatibility window (a mismatch is a warning, not an error, so you can deliberately carry a patch forward).

**`kind: revert`** synthesizes a reverse patch from a pinned commit, which is cleaner than maintaining a hand-written revert that drifts. Any patch failure aborts the `patch` stage with the rejected hunks written to `work/logs/patch-<id>.rej` and the tree left in a clean, unpatched state — the orchestrator never leaves a half-patched tree for the next run to trip over.

---

## End of Part I

Part I has established the document frame, the type system that every remaining section is written in, the label/profile mechanism that specializes documents per machine class, and the verified-input gate. Parts II–V apply that machinery to the actual build and to the service/data/publishing fabric.

# gen_kernel — Production Manual

## Part II — Configuration and Compilation

**Schema:** `genkernel/v1` · **Stages covered:** `configure`, `build`, `modules`, and the kernel-side prerequisites of `runtime`

*Continues from Part I (§0–§6). Section numbering, type notation, error-code format, and merge semantics are unchanged. Where Part I referenced an option in passing, this part defines it normatively.*

---

## 7. `kconfig` — configuration assembly

This is the section that most determines what machine you get, and it is the section with the most machinery behind it. `gen_kernel` does not treat `.config` as a file you edit; it treats it as a **derived artifact** assembled from ordered, versioned inputs and then closed over the kernel's own dependency graph. Understanding the assembly order in §7.2 removes essentially all confusion about "why did my symbol come out differently than I wrote it."

### 7.1 The shape of the section

```yaml
kconfig:
  base: defconfig
  arch: "${param.target_arch}"
  fragments:
    - pack: hardened-base/core
    - path: fragments/latency.cfg
      when: "label.rt.latency"
  packs:
    - pack: kconfig/hardened-base
      version: "^2.4"
      select: [core, lockdown]
      with: { level: 2 }
  set:
    CONFIG_HZ: 1000
    CONFIG_SCHED_CLASS_EXT: y
  unset: [CONFIG_DEBUG_INFO_NONE]
  assert:
    - "CONFIG_SCHED_CLASS_EXT == y"
    - "CONFIG_BPF_SYSCALL == y"
  conflict_policy:
    unresolved: fail
    downgrade: deny
  roundtrip:
    capture: fragments/90-local.cfg
    save: savedefconfig
  report:
    path: work/out/reports/config.report.yaml
  drift:
    baseline: baselines/wk-main.config
    policy: fail
```

Every key here is optional except `base`, and every key is legal inside a profile overlay. The section is *root-mergeable*: a profile may add fragments, change `set` entries, or tighten `conflict_policy` without restating the rest.

### 7.2 Assembly order (normative)

The effective `.config` is produced by exactly this sequence. It is deterministic and is recorded, step by step, in `config.report.yaml`.

1. **Seed.** `base` produces the starting configuration (`defconfig`, an arch defconfig, `allnoconfig`, a saved file, etc.).
2. **Packs.** Each entry in `packs`, in declaration order, expands its `select` list into fragments which are applied in the pack's own internal order.
3. **Fragments.** The merged `fragments` list is sorted by `priority` (ascending, default `50`), with ties broken by declaration order. `when:` guards are evaluated first and false entries are dropped entirely.
4. **`set`.** Explicit symbol assignments, applied last among the *requested* inputs. `set` always wins over any fragment.
5. **`unset`.** Explicit `n` assignments, applied after `set` (so `unset` beats `set` for the same symbol — deliberately, so a profile can veto).
6. **Closure.** `olddefconfig` resolves dependencies, selects, implies, and choices against the real Kconfig database of the pinned tree.
7. **Assertions.** `assert` and `expect` are evaluated against the *post-closure* configuration.
8. **Checks.** Cross-section consistency checks (firmware, module policy, runtime lanes, initramfs) run last.

The critical consequence: **steps 1–5 express intent; step 6 expresses reality.** A symbol you set to `y` whose dependencies are unmet is not silently kept — it is dropped by the kernel's own tooling and reported as `dropped` with the unmet dependency expression. `gen_kernel`'s job is to make that drop *visible and fatal* rather than something you discover on a machine that will not boot.

### 7.3 `base` — the seed

**`base`** accepts a well-known target name or a file reference. The well-known names are `defconfig` (the arch default, which is the right choice for general-purpose machines), `allnoconfig` (everything off; the correct seed for minimal/appliance builds where you want to *add* rather than subtract), `tinyconfig` (upstream's curated minimal seed), `allmodconfig` and `allyesconfig` (coverage builds for CI, never for shipping), `randconfig` (fuzz builds, requires `seed`), and any arch-specific `<name>_defconfig` present in `arch/<arch>/configs/`. A file reference is written `file:configs/wk-main.config` and loads a full saved configuration.

Use `file:` when you are migrating an existing hand-maintained configuration into the factory: import it once as the base, then progressively extract intent into fragments until the base can be reduced to `defconfig`. That migration path is supported and is the recommended way to adopt `gen_kernel` on a machine that already has a working config. Do **not** stay on a monolithic `file:` base permanently — it defeats drift detection, pack reuse, and per-symbol provenance, because the report can only attribute every symbol to "the base file."

**`base_file`** is an explicit path form used when `base: file` is too terse for readability; supplying both is an error. **`arch`** selects `ARCH=` for the Kconfig front-end and defaults to `${param.target_arch}` if such a parameter exists, otherwise to the build host. It MUST agree with `build.arch`; disagreement is `GK-KCFG-001` rather than a confusing downstream failure.

**`seed`** is an integer used only by `base: randconfig`. It is recorded in the manifest so a fuzz failure can be reproduced exactly. Under `ops/reproducible`, `randconfig` without a `seed` is rejected.

**`allconfig`** supplies a `KCONFIG_ALLCONFIG` seed file for the `all*` bases, constraining the randomized/maximal space (for example forcing `CONFIG_64BIT=y` before `randconfig`). It is ignored for other bases and warns if supplied.

### 7.4 `fragments` — the unit of intent

A fragment is a plain-text kernel configuration fragment, byte-compatible with what `scripts/kconfig/merge_config.sh` consumes:

```
CONFIG_PREEMPT=y
CONFIG_HZ_1000=y
# CONFIG_HZ_250 is not set
CONFIG_SCHED_CLASS_EXT=y
```

`gen_kernel` additionally accepts an optional metadata header inside the same file, delimited by `#---` lines, so a fragment can be self-describing without a sidecar:

```
#---
id: latency-core
doc: "Latency-biased preemption and tick rate for interactive desktops."
requires: ["SMP"]
conflicts: ["CONFIG_PREEMPT_NONE"]
priority: 30
since: "1.4"
#---
CONFIG_PREEMPT=y
CONFIG_HZ_1000=y
```

**Fragment list entries** take one of three mutually exclusive forms: `pack:` (a namespaced reference into an imported pack, e.g. `pack:hardened-base/core`), `path:` (a file, resolved per §4.2 `path` rules), or `inline:` (a literal block of config lines, useful for two or three symbols where creating a file would be ceremony). Inline fragments are attributed in the report as `<document>:inline#N` so provenance is never lost.

**`when`** is a guard expression over labels, params, and facts. A false guard removes the fragment before ordering, which means it also does not participate in conflict detection — this is how one document carries both AMD and NVIDIA branches cleanly. **`priority`** is an integer, default 50; lower applies earlier, higher applies later and therefore wins on conflicting symbols. Reserve a convention in your repository: 10–29 for hardware enablement, 30–49 for workload tuning, 50–69 for security posture, 70–89 for local/site overrides, 90–99 for menuconfig capture. Documented conventions matter more than the specific numbers, because priority ties across unrelated profiles are what produce `GK-PROF-003`.

**`state: absent`** on a fragment entry removes it during profile merging; **`fragments.remove`** removes by exact reference. Both operate on the *merged* list, so a profile can remove something a parent profile appended. **`fragments.append` / `.prepend`** are the surgical list forms from Part I §2.2 and are strongly preferred over replacing the whole list.

**`optional: true`** permits a fragment file to be missing without error. This exists for site-local overrides that only some builders have; it is *not* a way to silence a typo, and under `channel: stable`+ the policy `policies.allow_optional_fragments` defaults to false.

#### Ordering algebra and conflict detection

Two fragments conflict when they assign different values to the same symbol. Conflicts are resolved by order (later wins) but are always **recorded**, and `merge.strategy` decides whether they are also fatal:

- **`ordered`** (default): later wins, every override is recorded in the report under `overrides` with both sources and both values. This is the right default because security packs legitimately override workload packs.
- **`last-wins`**: identical resolution, but overrides are only counted, not enumerated. Cheaper reports on very large fragment sets; loses audit detail. Not permitted under `ops/reproducible`.
- **`strict`**: any conflicting assignment is an error naming both fragments and the symbol. Use this in CI for a curated pack set where every conflict is a genuine authoring mistake.

**`merge.allow_override`** is a list of symbols exempted from `strict`, which lets you adopt `strict` incrementally on a legacy fragment set. **`merge.strict_symbols`** inverts the model: only the listed symbols are conflict-checked, everything else is `ordered`. Pick one model per repository and stay with it.

### 7.5 `packs` — versioned fragment bundles

A pack is a versioned, digest-pinned collection of fragments plus metadata, imported per Part I §2.3. Declaring it under `kconfig.packs` (rather than only in `imports`) lets you parameterize and subset it at the point of use.

```yaml
kconfig:
  packs:
    - pack: kconfig/hardened-base
      version: "^2.4"
      as: hard
      select: [core, lockdown, lsm]
      exclude: [debug-hooks]
      with:
        level: 2
        lockdown: integrity
      priority: 60
    - pack: kconfig/rt-tuning
      version: "1.9.0"
      select: ["*"]
      when: "label.rt.latency || label.rt.preempt-full"
```

**`select`** names the pack's fragment groups; `["*"]` takes all in the pack's declared order. **`exclude`** subtracts from the selection and is applied after `select`, so `select: ["*"], exclude: [debug-hooks]` is the idiomatic "everything but." **`with`** passes typed parameters into the pack, which is how a single hardening pack supports levels 1–3 without shipping three copies. Passing an undeclared parameter is an error naming the pack's accepted parameter list — packs are typed contracts, not string templates.

**`priority`** on a pack entry sets the base priority for every fragment it contributes; individual fragments inside the pack may offset from it. This gives you one knob to say "security posture applies after workload tuning" without editing the pack. **`as`** overrides the import alias for reference purposes. **`version`** here MUST be compatible with the version locked in `imports`; a mismatch is `GK-KCFG-004`, because silently using two versions of the same pack in one document is never what anyone wants.

Packs are cached by digest under `work/cache/packs/`. Editing a cached pack is detected and refused. To iterate on a pack, develop it as a `path:` import pointing at a working directory and switch to a versioned `pack:` reference when you cut a release.

### 7.6 `set` and `unset` — explicit assignments

**`set`** is a map of `CONFIG_*` symbols to values. Keys are typed `kconfig_symbol` and validated against the resolved tree; values are typed by the symbol's actual Kconfig type, not by YAML appearance. That means `CONFIG_HZ: 1000` is an int assignment, `CONFIG_DRM_AMDGPU: y` is tristate, `CONFIG_CMDLINE: "console=tty0"` is a string and MUST be quoted if it contains special characters, and `CONFIG_DEFAULT_SECURITY: "apparmor"` is a choice selection.

Because values are typed against the real symbol, three common errors are caught at `resolve` rather than after a build: assigning `m` to a bool symbol, assigning a value outside a symbol's `range`, and selecting a choice option that does not exist in this series. The diagnostic includes the symbol's declared type, its range or choice list, and its dependency expression.

**`unset`** is a list of symbols forced to `n`. It is applied after `set` and is the correct way for a profile to veto an inherited assignment. Writing `CONFIG_X: n` inside `set` achieves the same value but is *weaker* — a later profile's `set` would override it, whereas `unset` entries accumulate across profiles and cannot be re-enabled except by explicitly removing them from the list. Use `unset` for policy vetoes ("this product never ships debug hooks") and `set: {X: n}` for ordinary configuration.

Both keys accept interpolation, so `CONFIG_HZ: "${param.hz}"` and `CONFIG_CMDLINE: "${var.cmdline}"` are idiomatic. Interpolation happens before type coercion, so a parameter typed `tristate` flows through correctly.

### 7.7 `assert` and `expect` — post-closure guarantees

**`assert`** is a list of expressions that MUST hold after closure; failure aborts `configure` with exit code 6. **`expect`** is the same but produces a warning. Expressions support comparison against tristate and numeric values, the boolean operators from Part I §4.2, and a small set of predicates.

```yaml
kconfig:
  assert:
    - "CONFIG_SCHED_CLASS_EXT == y"
    - "CONFIG_BPF_SYSCALL == y && CONFIG_DEBUG_INFO_BTF == y"
    - "CONFIG_MODULE_SIG_FORCE == y"
    - expr: "CONFIG_NR_CPUS >= fact.cpu.cores"
      message: "NR_CPUS must cover the build/target core count."
    - predicate: no_unmet
      symbols: [CONFIG_DRM_AMDGPU, CONFIG_NVME_CORE]
    - predicate: firmware_present
      for: [CONFIG_DRM_AMDGPU]
  expect:
    - "CONFIG_PREEMPT == y"
```

The object form adds **`message`** (operator-facing remediation text — write it, because a bare assertion failure on a 400-symbol config is miserable to debug), **`when`** (guard the assertion itself, for series-dependent guarantees), and **`severity`** (promote an `expect` to fatal for a specific profile).

Predicates are the high-value part. **`no_unmet`** asserts that the named symbols survived closure with their requested values — this is the single most useful assertion in the section, because it converts silent dependency drops into build failures. **`firmware_present`** cross-checks that every driver listed has its firmware files available from `sources.firmware` after subset pruning. **`module_consistency`** checks that nothing required at boot is `m` when `modules.initramfs` would omit it. **`lane_ready`** asserts the kernel prerequisites of every enabled `runtime.lanes` entry (§10.4). **`size_bound`** asserts the resulting kernel image fits a declared budget, evaluated late at `build`.

Assertions are the mechanism by which a profile *guarantees* a property rather than merely requesting it. A hardening profile that only appends fragments can be defeated by a later fragment; a hardening profile that also asserts `CONFIG_SECURITY_LOCKDOWN_LSM == y` cannot be.

### 7.8 `conflict_policy` — how much the orchestrator may decide for you

Closure will change values you did not ask it to change: selecting implied symbols, resolving choice groups, honoring `select` statements. `conflict_policy` bounds how much of that is acceptable.

**`unresolved`** is `fail`‖`warn`‖`drop` and governs *requested-but-dropped* symbols. `fail` (default) aborts with the unmet dependency expression and the nearest satisfiable alternative. `warn` records and continues — appropriate during exploratory work. `drop` silently discards, and is refused under `ops/reproducible` and any `sec/*` label because it makes the document's stated intent untrustworthy.

**`downgrade`** is `allow`‖`deny` and governs `y → m` demotions that closure may perform when a symbol is only reachable as a module. Default `deny`, because a demotion changes your boot story: something you expected in the kernel is now a module that may not be in the initramfs. **`upgrade`** governs `m → y` promotions (default `deny` for the mirror-image reason: it grows the kernel image and can break `size_bound`). **`auto_select`** (default `true`) permits closure to enable symbols you never mentioned because a `select` demanded them; setting it `false` makes any such symbol an error, which is a very strict but occasionally useful auditing mode for minimal builds.

**`choice_policy`** decides what happens when two fragments select different options of the same choice group: `last-wins` (default, consistent with fragment ordering) or `fail`. **`allow_override`** lists symbols exempt from the policy, for the handful of cases where you genuinely want closure to decide.

### 7.9 `roundtrip` — the menuconfig workflow

Interactive configuration is supported and is a first-class workflow, not an escape hatch. The rule is: **menuconfig never mutates a pack, a base, or an existing fragment.** It writes to a designated capture fragment.

```yaml
kconfig:
  roundtrip:
    capture: fragments/90-local.cfg
    save: savedefconfig      # savedefconfig | full | delta
    normalize: true
    diff_report: true
    editor: menuconfig       # menuconfig | nconfig | xconfig | gconfig
    promote_to: null
```

The workflow is:

```
gen_kernel.py config            # assemble through step 6, write .config
gen_kernel.py menuconfig        # interactive; on exit, capture the delta
gen_kernel.py config --check    # re-assemble with the capture fragment; assert
gen_kernel.py diff --config     # show requested vs effective vs captured
```

**`capture`** is the fragment path that receives your changes. It is created if absent and is automatically appended to `fragments` at priority 90 unless you place it explicitly. **`save`** controls what is written: `delta` writes only symbols whose values differ from the pre-menuconfig assembly (the most useful mode — it produces a small, reviewable fragment); `savedefconfig` runs the kernel's minimizer and writes a canonical minimal config; `full` writes the entire `.config` and is discouraged because it freezes every closure decision into your document, including ones that should be re-derived when the kernel series changes.

**`normalize`** sorts and canonicalizes the captured fragment (strips redundant symbols already implied by dependencies, converts `# CONFIG_X is not set` forms consistently) so that two people running menuconfig on the same starting config produce byte-identical captures. This matters for review diffs and for reproducibility. **`diff_report`** writes `work/out/reports/menuconfig.delta.yaml` listing every changed symbol with old value, new value, and whether the change was direct or a closure consequence — this is what you paste into a code review.

**`promote_to`** is the deliberate path from local capture to reusable pack: naming a pack group here causes `gen_kernel.py config --promote` to move the capture's contents into that pack's working directory and empty the capture. Promotion is an explicit command, never automatic.

### 7.10 `report` and `drift`

**`report.path`** sets the output location; **`report.include`** selects sections: `requested` (every symbol any input asked for, with source attribution), `effective` (the post-closure value of every symbol), `dropped` (requested but not honored, with the unmet expression), `overrides` (conflict resolutions), `unmet` (dependency expressions that could not be satisfied), `provenance` (per-symbol: which file, which line, which pack version), and `stats`. The default is everything except `effective`, which is large; `--full-report` forces it on.

Per-symbol provenance is the feature that makes this section auditable. When someone asks "why is `CONFIG_X` enabled on this machine?", `gen_kernel.py show --symbol CONFIG_X` answers with the full chain: requested by `fragments/latency.cfg:12`, priority 30, overrode `pack:hardened-base/core` priority 60's value… and the closure decision that followed. This command should be the second thing you learn after `show --effective`.

**`drift`** compares the effective configuration against a committed baseline. **`baseline`** is a path to a saved config; **`policy`** is `fail`‖`warn`‖`off`; **`tolerance`** lists symbols or glob patterns whose change is acceptable (version strings, `CONFIG_CC_VERSION_TEXT`, anything legitimately host-dependent). Drift detection is what catches "we bumped the kernel point release and silently lost a hardening option because upstream renamed it." Run it in CI on every source bump; the failure message names each drifted symbol and the upstream commit that changed its availability when that can be determined from the tree.

```yaml
kconfig:
  drift:
    baseline: baselines/wk-main-6.12.config
    policy: fail
    tolerance:
      - CONFIG_CC_VERSION_TEXT
      - CONFIG_LOCALVERSION*
      - CONFIG_DEFAULT_HOSTNAME
    on_series_change: warn
```

**`on_series_change`** relaxes drift to a warning when the kernel *series* changed (6.12 → 6.13), because symbol churn is expected there, while keeping it fatal for point releases where churn indicates a real regression.

### 7.11 Samples

**A. Latency-biased AMD workstation** — the everyday desktop case.

```yaml
kconfig:
  base: defconfig
  packs:
    - { pack: kconfig/hardened-base, version: "^2.4", select: [core], with: { level: 1 }, priority: 60 }
  fragments:
    - { path: fragments/amdgpu.cfg,        priority: 10 }
    - { path: fragments/nvme-fast.cfg,     priority: 15 }
    - { path: fragments/preempt-latency.cfg, priority: 30 }
    - { path: fragments/sched-ext.cfg,     priority: 35 }
    - { path: fragments/desktop-io.cfg,    priority: 40 }
  set:
    CONFIG_HZ: "${param.hz}"
    CONFIG_PREEMPT: y
    CONFIG_SCHED_CLASS_EXT: y
    CONFIG_DEBUG_INFO_BTF: y
    CONFIG_NR_CPUS: "${max(fact.cpu.cores, 64)}"
  assert:
    - predicate: no_unmet
      symbols: [CONFIG_DRM_AMDGPU, CONFIG_SCHED_CLASS_EXT, CONFIG_NVME_CORE]
    - predicate: firmware_present
      for: [CONFIG_DRM_AMDGPU]
    - "CONFIG_BPF_SYSCALL == y"
  conflict_policy: { unresolved: fail, downgrade: deny }
  roundtrip: { capture: fragments/90-local.cfg, save: delta }
  drift: { baseline: baselines/wk-main-6.12.config, policy: fail }
```

**B. Hardened server, strict merging, guarantees not requests.**

```yaml
kconfig:
  base: defconfig
  merge: { strategy: strict, allow_override: [CONFIG_HZ, CONFIG_NR_CPUS] }
  packs:
    - pack: kconfig/hardened-base
      version: "2.4.1"
      select: [core, lockdown, lsm, audit]
      with: { level: 3, lockdown: confidentiality }
      priority: 70
  fragments:
    - { path: fragments/server-sched.cfg, priority: 40 }
    - { path: fragments/rdma.cfg, when: "label.hw.rdma", priority: 12 }
  set:
    CONFIG_HZ: 250
    CONFIG_PREEMPT_VOLUNTARY: y
    CONFIG_MODULE_SIG_FORCE: y
    CONFIG_SECURITY_LOCKDOWN_LSM_EARLY: y
  unset:
    - CONFIG_DEBUG_FS
    - CONFIG_KEXEC
    - CONFIG_PROC_KCORE
    - CONFIG_DEVMEM
  assert:
    - "CONFIG_SECURITY_LOCKDOWN_LSM == y"
    - "CONFIG_MODULE_SIG_FORCE == y"
    - "CONFIG_BPF_UNPRIV_DEFAULT_OFF == y"
    - expr: "CONFIG_AUDIT == y && CONFIG_AUDITSYSCALL == y"
      message: "Audit is mandatory for the server posture; check pack level."
  conflict_policy: { unresolved: fail, downgrade: deny, upgrade: deny, choice_policy: fail }
```

**C. Minimal kiosk from `allnoconfig`, additive by design.**

```yaml
kconfig:
  base: allnoconfig
  fragments:
    - { pack: minimal/core, priority: 10 }
    - { path: fragments/kiosk-drivers.cfg, priority: 15 }
    - { path: fragments/ro-root.cfg, priority: 50 }
  set:
    CONFIG_MODULES: n
    CONFIG_DEVTMPFS: y
    CONFIG_DEVTMPFS_MOUNT: y
    CONFIG_TMPFS: y
    CONFIG_OVERLAY_FS: y
    CONFIG_PRINTK: y
    CONFIG_BINFMT_ELF: y
  assert:
    - predicate: module_consistency
    - predicate: size_bound
      max_image: 12MiB
  conflict_policy: { unresolved: fail, auto_select: true }
  report: { include: [requested, dropped, provenance, stats] }
```

**D. Cross-arch arm64 SBC with a vendor defconfig base.**

```yaml
kconfig:
  base: file:configs/sbc-rk3588.config
  arch: arm64
  fragments:
    - { path: fragments/arm64-errata.cfg, priority: 10 }
    - { path: fragments/sbc-thermal.cfg,  priority: 20 }
    - { path: fragments/rt-deterministic.cfg, when: "label.rt.deterministic", priority: 35 }
  set:
    CONFIG_ARCH_ROCKCHIP: y
    CONFIG_CMDLINE: "console=ttyS2,1500000 rootwait"
  assert:
    - "CONFIG_OF == y"
    - predicate: no_unmet
      symbols: [CONFIG_ARCH_ROCKCHIP, CONFIG_PINCTRL_ROCKCHIP]
  roundtrip: { save: savedefconfig, normalize: true }
```

**E. CI coverage build (never shipped).**

```yaml
profiles:
  coverage:
    match: "ops/ci && use/build"
    overlay:
      kconfig:
        base: randconfig
        seed: 20261223
        allconfig: configs/ci-constraints.cfg
        assert: []
        expect: []
        conflict_policy: { unresolved: warn, downgrade: allow, upgrade: allow }
        drift: { policy: off }
      build:
        targets: [vmlinux]
        keep_going: true
      artifacts: { sign: false, retention: 7d }
```

### 7.12 Error catalog (configure stage, exit 6)

| Code | Meaning | First action |
|---|---|---|
| `GK-KCFG-001` | `kconfig.arch` disagrees with `build.arch` | Set both from `${param.target_arch}` |
| `GK-KCFG-002` | Unknown symbol in `set`/`unset`/fragment | Check series; use the suggested name |
| `GK-KCFG-003` | Requested symbol dropped by closure | Read the unmet expression in the report |
| `GK-KCFG-004` | Pack version conflict with `imports` | Align the two version specifiers |
| `GK-KCFG-005` | Assertion failed | Read `message`; check fragment priorities |
| `GK-KCFG-006` | Forbidden downgrade/upgrade | Enable the dependency, or accept `m` explicitly |
| `GK-KCFG-007` | Strict-merge conflict | Reorder priorities or add to `allow_override` |
| `GK-KCFG-008` | Drift vs baseline exceeded tolerance | Review the diff; re-baseline deliberately |
| `GK-KCFG-009` | Firmware missing for an enabled driver | Add the subset to `sources.firmware` |
| `GK-KCFG-010` | Capture fragment would mutate a pack | Move the change to a local fragment |

---

## 8. `build` — toolchain and compilation policy

`build` turns the configured tree into artifacts. Its options divide into four groups: *what compiles it* (toolchain), *how hard it tries* (parallelism, limits), *what it emits* (targets, debug info), and *how reproducible it is* (normalization, environment control).

### 8.1 Toolchain selection

```yaml
build:
  toolchain: clang-lto
  toolchain_source: toolchain-aarch64      # ref<source>, optional
  version_min: "18.1"
  arch: "${param.target_arch}"
  cross_compile: "${var.cross}"
  llvm: true
  rust: { enabled: false }
```

**`toolchain`** is an enum with five values, and the choice is consequential rather than cosmetic. `gcc` is the reference path: maximum compatibility with out-of-tree modules, the widest arch coverage, and the toolchain most kernel code is tested against. `clang` builds with LLVM and is required for several modern features (notably some BPF and CFI paths); it is the default recommendation for anything using `jit` heavily. `clang-lto` implies `clang` plus ThinLTO and is the choice for hardened production builds where CFI is wanted — it costs significant link time and memory. `gcc-plugin` enables GCC plugin-based hardening (structleak, randstruct) and is mutually exclusive with the LLVM paths. `lowl` routes compilation through your `lowl` systems compiler; it is **experimental**, gated by `policies.experimental_toolchains`, refuses to run under `channel: stable`+ unless explicitly unlocked, and currently supports a restricted target set. Treat `lowl` as a research lane with its own CI, not a production default.

**`toolchain_source`** references a `sources` entry of `kind: toolchain`, which pins and verifies the compiler itself. Without it, the orchestrator uses a host toolchain and records its exact version in the manifest — acceptable for development, insufficient for reproducible production builds. **`version_min`** (and optional `version_max`) bound acceptable versions and fail early with a clear message rather than producing a confusing compile error three minutes in. **`cross_compile`** is the `CROSS_COMPILE=` prefix; it MUST be empty for native builds and MUST be set when `arch` differs from the host. The `var.cross` idiom from Part I §4.4 is the recommended way to keep this consistent.

**`llvm`** is a boolean that sets `LLVM=1` for the whole build including host tools and binutils substitutes. It is implied by `clang`/`clang-lto`; setting it explicitly with `toolchain: gcc` is an error rather than a mixed-toolchain build, because mixed GNU/LLVM builds are a reproducibility hazard. **`rust`** enables the kernel's Rust support; when enabled, the orchestrator verifies `rustc`/`bindgen` version compatibility against the pinned tree and fails with the exact supported range if mismatched. Rust support is a per-series capability and is not assumed.

### 8.2 Effort, parallelism, and limits

```yaml
build:
  jobs: "${min(cpu_count(), 32)}"
  matrix_parallel: 2
  load_limit: "${cpu_count()}"
  nice: 10
  ionice: idle
  timeout: 90m
  keep_going: false
  memory_guard: { min_free: 4GiB, action: throttle }
  remote: { kind: none }
```

**`jobs`** is `make -j`. The `${min(cpu_count(), N)}` idiom exists because link-time memory, not CPU, is the binding constraint on kernel builds — an LTO link of a large config can need tens of gigabytes, and 128 parallel jobs on a 64 GB machine will OOM. **`matrix_parallel`** caps how many fan-out cells build concurrently; total concurrency is `jobs × matrix_parallel`, and the orchestrator warns when that product exceeds `fact.cpu.cores × 2`.

**`load_limit`** is `make -l`, a soft brake that stops launching new jobs above a load average. It is the cheapest protection against a build making an interactive workstation unusable. **`nice`** and **`ionice`** set scheduler and I/O priority for the whole build process tree; `ionice: idle` plus `nice: 10` is the recommended "build while I work" profile. **`timeout`** is a wall-clock bound per cell, enforced with a graceful terminate then kill, and produces exit 7 with the last 200 log lines surfaced. **`keep_going`** is `make -k`; use it in coverage CI to collect all errors in one run, never in production where the first error is the real one.

**`memory_guard`** watches available memory and throttles job launch (`action: throttle`) or aborts (`action: fail`) before the OOM killer picks a victim. `min_free` is a `bytesize`. This is more reliable than guessing a safe `-j` because config size varies enormously between profiles. **`remote`** configures distributed compilation (`kind: none|distcc|icecc`, plus `hosts`, `auth`, `tls`); it is disabled by default and is refused under `ops/airgap` and `sec/*` labels, since sending preprocessed kernel source to another host is a disclosure decision, not a performance tweak.

### 8.3 Flags, optimization, and hardening

```yaml
build:
  flags:
    opt: "-O2"
    lto: thin
    cfi: true
    retpoline: true
    prefix_map: true
    kcflags: ["-fno-strict-aliasing"]
    kaflags: []
    kldflags: []
    warnings: 1
    sparse: false
  debug_info: btf
  btf: { enabled: true, modules: true, pahole_min: "1.25" }
  strip: none
```

**`flags.opt`** overrides the kernel's optimization level. `-O2` is the supported default; `-O3` is not supported by upstream and is gated behind `policies.allow_unsupported_opt`; `-Os`/`-Oz` are legitimate for size-constrained embedded targets and are checked against `size_bound`. **`flags.lto`** is `none|thin|full` and MUST be `none` for GCC toolchains; `thin` is the practical choice, `full` is rarely worth its link cost. **`flags.cfi`** enables Clang CFI, requires `clang-lto`, and auto-asserts the corresponding Kconfig symbols — the orchestrator adds those assertions for you rather than letting you build a kernel that silently lacks the protection you asked for.

**`flags.retpoline`** controls the Spectre-v2 mitigation strategy and interacts with `CONFIG_RETPOLINE`/`CONFIG_MITIGATION_*`; a mismatch between the flag and the config is a `configure`-stage error. **`flags.prefix_map`** injects `-fmacro-prefix-map` and `-ffile-prefix-map` so absolute build paths do not land in the binary; it is forced on under `reproducibility: strict` and is the single highest-value reproducibility flag. **`kcflags`/`kaflags`/`kldflags`** are raw escape hatches appended to `KCFLAGS`/`KAFLAGS`/`LDFLAGS`. They are recorded verbatim in the manifest, and under `strict` reproducibility any flag not on the known-deterministic allowlist produces a warning naming the flag. Use them sparingly; every raw flag is a future debugging session.

**`flags.warnings`** sets `W=` (0–3). `W=1` is a good CI default; `W=2`/`W=3` are noisy on a stock tree and are typically used with `keep_going` for audit runs. **`flags.sparse`** sets `C=1` or `C=2` for static analysis; it roughly doubles build time and is intended for a separate CI lane.

**`debug_info`** is `none|reduced|full|btf|split`. This option has more downstream consequence than any other in the section: `btf` is **required** for the `jit` section (eBPF CO-RE and sched_ext), `full` is required for meaningful crash analysis, `reduced` is the pragmatic middle, `split` produces separate `.debug` files that `artifacts` can publish independently, and `none` produces the smallest image but disables both BTF and useful debugging. Selecting `none` while `jit.enabled` is true is a hard error with a one-line fix suggestion. **`btf.modules`** additionally emits module BTF, needed if you attach BPF programs to out-of-tree modules. **`btf.pahole_min`** bounds the `pahole` version, because BTF generation with an old pahole silently produces incomplete type info — a failure mode that is very hard to diagnose downstream.

**`strip`** is `none|debug|all` and applies to the packaged artifacts, not the build tree. `all` on `vmlinuz` is usually wrong (the kernel image is already stripped appropriately by its own build); it is meaningful for modules and userspace payloads.

### 8.4 Targets and outputs

```yaml
build:
  targets: [bzImage, modules, dtbs]
  out: "${var.objdir}"
  variant: "${param.build_variant}"
  localversion: "${var.krel}"
  host_tools: [objtool, bpftool, pahole-check]
  checks:
    max_image: 24MiB
    max_modules_size: 400MiB
    forbidden_symbols: [CONFIG_KGDB]
```

**`targets`** defaults to the arch-appropriate image target plus `modules`. Legal values include `vmlinux`, `bzImage`, `Image`, `Image.gz`, `zImage`, `uImage`, `modules`, `dtbs`, `headers`, `tar-pkg`, `rpm-pkg`, `deb-pkg`, and `tools/*`. The packaging targets (`*-pkg`) are supported but discouraged in the factory: the `.gkb` bundle is the packaging contract, and emitting a distro package alongside it creates two competing installation stories. Use them only when integrating with an external distro pipeline.

**`out`** is the `O=` directory. It MUST be unique per matrix cell — the `${var.objdir}` idiom from Part I guarantees this, and the orchestrator refuses to run two cells into the same `out`. **`variant`** is a label recorded in the manifest and used in output naming; it does not itself change flags (profiles do that). **`localversion`** sets `CONFIG_LOCALVERSION` and therefore `uname -r`; it MUST match what `image.boot_entry_title` and the module install path expect, which is why Part I insists on computing it once as `var.krel`.

**`host_tools`** names in-tree host utilities to build and stage into the bundle. `bpftool` is effectively mandatory when `jit` is enabled; `objtool` is built automatically as a build dependency and listing it is harmless. **`checks`** are late assertions evaluated on the built artifacts: `max_image`, `max_modules_size`, `max_initramfs_size`, `forbidden_symbols`, and `required_files`. They fail the `build` stage (exit 7) rather than allowing an oversized artifact to reach `image` and fail there.

### 8.5 Reproducibility and environment control

```yaml
build:
  reproducibility: strict
  network: deny
  env:
    SOURCE_DATE_EPOCH: "${meta.provenance.epoch}"
    KBUILD_BUILD_TIMESTAMP: "@${meta.provenance.epoch}"
    KBUILD_BUILD_USER: "genkernel"
    KBUILD_BUILD_HOST: "factory"
    LC_ALL: C
    TZ: UTC
  ccache:
    enabled: true
    dir: work/cache/ccache
    max_size: 40G
    sloppiness: [file_macro, time_macros]
    compression: true
```

**`build.reproducibility`** and **`meta.provenance.reproducibility`** both exist; the **effective value is the stricter of the two**, and the report states which one won. This resolves the apparent duplication in Part I: `meta` declares the product's guarantee, `build` declares this particular build's discipline, and neither can weaken the other. `strict` normalizes timestamps, user/host strings, locale, timezone, file ordering, and build paths; refuses known-nondeterministic features (naming them and suggesting the fragment that disables each); and verifies the result by building twice and comparing digests when `--verify-reproducible` is passed.

**`network: deny`** sandboxes the build stage so no compile step can reach the network. It is forced under `ops/airgap`. Combined with pinned toolchain sources and `--prefetch-all`, this is what makes a build auditable. **`env`** is an explicit, closed environment: the orchestrator constructs the build environment from a minimal base plus these entries rather than inheriting your shell. Variables not listed and not on the internal allowlist are **not passed**, which is why a build does not change behavior when your shell has an unusual `CFLAGS`. `policies.env_allow` (Part I §4.2) governs which `${env.*}` references may appear in the document at all.

**`ccache`** is safe for reproducibility provided `sloppiness` includes `time_macros` and `file_macro` and `prefix_map` is on; the orchestrator sets `CCACHE_BASEDIR` and `CCACHE_NOHASHDIR` appropriately and records the cache configuration in the manifest. `max_size` is a `bytesize`; `compression` trades CPU for disk. Note that ccache hits are *not* recorded as provenance events — the compiler invocation is logically identical — but cache statistics appear in the stage report so you can tell a cold build from a warm one.

### 8.6 Samples

**A. Production hardened clang-LTO build, reproducible.**

```yaml
build:
  toolchain: clang-lto
  toolchain_source: toolchain-llvm-18
  version_min: "18.1"
  arch: "${param.target_arch}"
  llvm: true
  jobs: "${min(cpu_count(), 24)}"
  matrix_parallel: 1
  memory_guard: { min_free: 8GiB, action: throttle }
  timeout: 120m
  flags:
    lto: thin
    cfi: true
    retpoline: true
    prefix_map: true
    warnings: 1
  debug_info: btf
  btf: { enabled: true, modules: true, pahole_min: "1.25" }
  targets: [bzImage, modules]
  out: "${var.objdir}"
  localversion: "${var.krel}"
  host_tools: [bpftool]
  reproducibility: strict
  network: deny
  env:
    SOURCE_DATE_EPOCH: "${meta.provenance.epoch}"
    KBUILD_BUILD_USER: genkernel
    KBUILD_BUILD_HOST: factory
    LC_ALL: C
    TZ: UTC
  ccache: { enabled: true, dir: work/cache/ccache, max_size: 40G }
  checks: { max_image: 24MiB, max_modules_size: 400MiB }
```

**B. Cross-compiled arm64 SBC, size-constrained.**

```yaml
build:
  toolchain: gcc
  toolchain_source: toolchain-aarch64
  arch: arm64
  cross_compile: "aarch64-linux-gnu-"
  jobs: "${cpu_count()}"
  flags: { opt: "-Os", prefix_map: true, warnings: 0 }
  debug_info: reduced
  targets: [Image, modules, dtbs]
  out: "${var.objdir}"
  localversion: "${var.krel}"
  nice: 10
  ionice: idle
  checks: { max_image: 12MiB, max_modules_size: 80MiB }
  reproducibility: best-effort
```

**C. Interactive developer build — fast, warm, forgiving.**

```yaml
profiles:
  dev:
    match: "ops/debug && !ops/ci"
    overlay:
      build:
        toolchain: gcc
        jobs: "${cpu_count()}"
        flags: { lto: none, cfi: false, warnings: 1, prefix_map: false }
        debug_info: full
        ccache: { enabled: true, max_size: 60G }
        reproducibility: off
        timeout: 0
        keep_going: false
      kconfig:
        conflict_policy: { unresolved: warn, downgrade: allow }
        drift: { policy: warn }
      artifacts: { sign: false, retention: 3d }
```

**D. Four-cell matrix with shared fetch and bounded concurrency.**

```yaml
params:
  target:
    type: matrix
    axes: { arch: [x86_64, arm64], variant: [latency, throughput] }

build:
  arch: "${param.target.arch}"
  cross_compile: "${if(param.target.arch == 'arm64', 'aarch64-linux-gnu-', '')}"
  jobs: "${max(cpu_count() / 4, 4)}"
  matrix_parallel: 2
  out: "work/obj/${param.target.arch}/${param.target.variant}"
  localversion: "${var.krel}-${param.target.variant}"
  memory_guard: { min_free: 6GiB, action: throttle }
```

---

## 9. `modules` — module set, signing, and initramfs

The `modules` stage takes the compiled module set, decides what actually ships, signs it, and builds the early-userspace image. Its policy interacts tightly with `kconfig` (a `y`/`m` decision made there is a boot-time decision here) and with `image` (what the bootloader must be able to load).

### 9.1 Selection policy

```yaml
modules:
  policy: module-preferred
  include: ["drivers/net/**", "fs/**"]
  exclude: ["drivers/staging/**", "**/*_test.ko"]
  strip: debug
  compress: { format: zstd, level: 19 }
  depmod: { basedir: auto, system_map: true }
  blacklist: [nouveau, pcspkr]
  softdep: ["amdgpu pre: vfio-pci"]
  load_order: [nvme, xhci_pci, amdgpu]
  autoload:
    default: on-demand
    overrides: { amdgpu: boot, iwlwifi: on-demand }
    options: { nvme: { "io_queue_depth": 1024 } }
```

**`policy`** is `builtin-preferred`‖`module-preferred`‖`minimal`‖`as-configured`. `as-configured` (the default) ships exactly what the config produced and is the honest choice. `module-preferred` and `builtin-preferred` are *advisory*: they do not rewrite `.config`, they emit warnings and report entries where the config disagrees with the stated policy, so you can converge deliberately. `minimal` prunes the shipped set to modules reachable from the declared `load_order`, `autoload.overrides`, and the initramfs requirement closure — this can cut a distro-sized module tree by an order of magnitude for an appliance, but it MUST be paired with `predicate: module_consistency` assertions or you will eventually ship a machine that cannot see its own disk.

**`include`/`exclude`** are globs over the installed module tree, applied include-then-exclude. They are the pruning mechanism for `minimal` and for removing subsystems you enabled only to satisfy a dependency. **`strip`** (`none|debug|all`) and **`compress`** (`format: none|gzip|xz|zstd`, `level`) control module size; `zstd` at level 19 is a good default for shipping, level 3 for development where decompression speed at boot matters more than size. Note that compression must be supported by the target's `CONFIG_MODULE_COMPRESS_*` — the orchestrator cross-checks this and fails at `configure` rather than producing unloadable modules.

**`depmod`** controls dependency metadata generation; `basedir: auto` is correct for the bundle layout and should not be changed unless integrating with an external rootfs. **`blacklist`**, **`softdep`**, and **`load_order`** emit `modprobe.d` fragments into the bundle, which `gen_desktop` installs verbatim. **`autoload`** expresses intent that becomes both `modules-load.d` entries and initramfs driver inclusion: `boot` means "load unconditionally at boot," `on-demand` means "let udev/modalias handle it," `never` means "available but never automatic." `options` supplies module parameters and is typed as `map<string, map<string,string|int|bool>>`; values are validated against the module's declared `parm` types when the module is in-tree, which catches typos like `io_queue_depth` vs `io_queue_depth` misspellings before boot.

### 9.2 Out-of-tree modules

```yaml
modules:
  out_of_tree:
    - id: nvidia
      source: nvidia                       # ref<source>
      when: "param.gpu == 'nvidia-oot'"
      kernel_dir: "${var.objdir}"
      make_args: ["-j${build.jobs}", "SYSSRC=${var.objdir}"]
      targets: [modules]
      install_path: "updates/dkms"
      abi_window: "${meta.upstream.abi}"
      license: "MIT/GPL-2.0"
      signing: { inherit: true }
      dkms: { enabled: true, version: "${param.nvidia_series}" }
      autoload: { mode: boot }
      required: true
```

**`source`** references a verified `sources` entry; there is no way to build an out-of-tree module from an unverified source, which is deliberate — out-of-tree code runs in ring 0 and is the highest-value supply-chain target in the whole system. **`kernel_dir`** points at the built object tree (not the source tree); using the source tree is the most common out-of-tree build failure and produces a clear diagnostic here.

**`make_args`** and **`targets`** are the module's own build interface. **`install_path`** is relative to the module root; `updates/dkms` is the conventional location and gives correct `depmod` precedence over in-tree equivalents. **`abi_window`** declares the kernel ABI range the module is believed to support; building it against a tree outside that window is a warning by default and an error when `required: true` and `policies.strict_module_abi` is set. This is what prevents a cached module built for 6.12.7 from being reused against 6.13.

**`signing.inherit: true`** uses the document-level module signing key (§9.3); overriding it per-module is legal but almost always a mistake, because `CONFIG_MODULE_SIG_FORCE` trusts one keyring. **`dkms`** registers the module for on-target rebuilds; enabling it means the bundle must also carry the module source and a DKMS configuration, which `artifacts` handles. If you ship a fixed appliance with no on-target compilation, leave DKMS off and save the space. **`required: true`** makes a module build failure fatal; `false` records the failure and continues, which is appropriate for optional accelerator drivers in a general-purpose image.

### 9.3 Module signing

```yaml
modules:
  signing:
    enabled: true
    key: "${param.module_signing_key}"     # ref<secret>
    cert: certs/module-signing.x509
    hash: sha512
    algo: ecdsa-p384
    enforce: true
    save_key: false
```

**`enabled`** turns on `CONFIG_MODULE_SIG` and signs every shipped module. **`key`** MUST be a `ref<secret>` handle (Part I §4.6); a literal key path pointing at private material outside a provider is rejected. **`cert`** is the public X.509 certificate embedded into the kernel's trusted keyring via `CONFIG_MODULE_SIG_KEY` / `CONFIG_SYSTEM_TRUSTED_KEYS`. **`hash`** is `sha256|sha384|sha512`, with `sha384`+ required under `sec/cnsa2`. **`algo`** declares the key algorithm and is validated against the actual certificate — a mismatch here produces a kernel that silently refuses every module, so it is checked eagerly.

**`enforce: true`** sets `CONFIG_MODULE_SIG_FORCE`, meaning unsigned modules cannot load. This is the option that makes signing meaningful rather than decorative, and it is asserted by hardened packs. Turning it on with `out_of_tree` modules whose `signing.inherit` is false is a hard error. **`save_key: false`** (default, and forced under `strict` reproducibility) prevents the kernel build from generating and persisting an ephemeral signing key in the object tree — an autogenerated key is a reproducibility break and a custody problem. Under CNSA 2.0 posture, note the split described in Part IV: module signatures use the kernel-supported algorithms (ECDSA P-384 / RSA-3072+), while *bundle* and *component* signatures use ML-DSA-87; the manifest records both and the policy engine treats the kernel-side limitation as a documented exception, not a failure.

### 9.4 Initramfs

```yaml
modules:
  initramfs:
    enabled: true
    generator: dracut
    host_only: false
    modules_add: [nvme, dm-crypt, btrfs]
    modules_omit: [network, nfs]
    drivers_add: [nvme, xhci_pci]
    drivers_omit: [firewire]
    filesystems: [ext4, xfs, btrfs]
    compress: { format: zstd, level: 19 }
    early_microcode: true
    uki: { enabled: false }
    extra_files: ["configs/crypttab"]
    size_bound: 64MiB
```

**`generator`** is `dracut`‖`mkinitcpio`‖`custom`‖`builtin`. `dracut` is the recommended default and is what the factory tests against. `builtin` produces a minimal initramfs from the module closure alone, with no userspace beyond a static init — appropriate for appliances with no encrypted root and no complex storage, and it produces very small, very reproducible images. `custom` runs a declared `hooks` script and is the escape hatch for site-specific early userspace.

**`host_only`** is the most important option here and the most commonly mis-set. `true` includes only what the *build host* needs, which is correct when you build on the target machine and catastrophically wrong when you build in CI for a different machine — the resulting image will not find its root device. The orchestrator refuses `host_only: true` when `build.arch` differs from the host arch, and warns loudly when `ops/ci` is labeled. For factory builds, set it `false` and use `modules_add`/`drivers_add` to control size explicitly.

**`modules_add`/`modules_omit`** are generator-level module names (dracut modules, not kernel modules — the naming collision is unfortunate but upstream's). **`drivers_add`/`drivers_omit`** are kernel driver names. **`filesystems`** bounds which filesystem support is included. **`compress`** must be supported by `CONFIG_INITRAMFS_COMPRESSION_*`; cross-checked at `configure`. **`early_microcode`** prepends the CPU microcode cpio, which requires a corresponding `sources` entry and is validated for presence. **`uki`** produces a Unified Kernel Image instead of a separate initramfs; enabling it changes the `image` handoff contract (the bootloader entry points at the UKI rather than at `vmlinuz` + `initrd`), and `gen_desktop` reads that from the manifest automatically. **`size_bound`** fails the stage if the image exceeds the budget, which is the guard that keeps a "just add one more driver" spiral from silently breaking a size-constrained boot partition.

### 9.5 Samples

**A. Encrypted-root workstation.**

```yaml
modules:
  policy: as-configured
  compress: { format: zstd, level: 19 }
  strip: debug
  signing:
    enabled: true
    key: "${param.module_signing_key}"
    cert: certs/module-signing.x509
    hash: sha512
    algo: ecdsa-p384
    enforce: true
  initramfs:
    enabled: true
    generator: dracut
    host_only: false
    modules_add: [nvme, dm-crypt, systemd-cryptsetup]
    modules_omit: [network, nfs, iscsi]
    drivers_add: [nvme, xhci_pci, amdgpu]
    filesystems: [xfs, ext4]
    early_microcode: true
    compress: { format: zstd, level: 19 }
    size_bound: 64MiB
  autoload:
    default: on-demand
    overrides: { nvme: boot, amdgpu: boot }
```

**B. Appliance: no modules at all, builtin initramfs.**

```yaml
modules:
  policy: minimal
  initramfs:
    enabled: true
    generator: builtin
    filesystems: [ext4, overlay]
    compress: { format: xz }
    size_bound: 8MiB
  signing: { enabled: false }
  exclude: ["**/*"]
kconfig:
  assert:
    - "CONFIG_MODULES == n"
    - predicate: module_consistency
```

**C. Server with an out-of-tree accelerator and DKMS.**

```yaml
modules:
  out_of_tree:
    - id: nvidia
      source: nvidia
      when: "param.gpu == 'nvidia-oot'"
      kernel_dir: "${var.objdir}"
      make_args: ["-j${build.jobs}"]
      install_path: updates/dkms
      abi_window: "${meta.upstream.abi}"
      signing: { inherit: true }
      dkms: { enabled: true, version: "${param.nvidia_series}" }
      autoload: { mode: boot }
      required: true
  signing: { enabled: true, key: "${param.module_signing_key}", hash: sha384, enforce: true }
  initramfs:
    generator: dracut
    host_only: false
    modules_add: [nvme, mdraid, lvm]
    modules_omit: [bluetooth, sound]
    size_bound: 96MiB
  blacklist: [nouveau]
```

---

## 10. `runtime` — managed-runtime lanes

Lanes are the mechanism by which the OS carries managed runtimes as **first-class, pinned, verified payloads** rather than as packages someone installs later. A lane is a runtime implementation plus an ABI contract plus an isolation policy; a *personality* is a named binding of a lane to an entry point and a set of services.

### 10.1 Lane declaration

```yaml
runtime:
  default_lane: native
  lanes:
    jvm:
      enabled: true
      source: jdk-21-jlink              # ref<source>, kind: oci-layer | tarball
      version: "21.0.5"
      abi: jni/v1
      image: { kind: jlink, modules: [java.base, java.logging, jdk.unsupported], compress: zip-6 }
      flags: ["-XX:+UseZGC", "-XX:MaxRAMPercentage=50"]
      sealed: true
      kconfig_requires: [CONFIG_BINFMT_MISC, CONFIG_MEMFD_CREATE, CONFIG_SECCOMP]
    llvm:
      enabled: true
      source: llvm-runtime-18
      version: "18.1.8"
      abi: llvm-c/v2
      jit: { engine: orc, opt: 2, target_triples: ["${param.target_arch}"] }
      bitcode: { embed: true, strip_source: true }
      sealed: true
    msil:
      enabled: false
      source: coreclr-8
      version: "8.0.11"
      abi: clr/v4
      aot: { enabled: false, mode: tiered }
      sealed: true
    lowl:
      enabled: false
      experimental: true
      source: lowl-runtime
      abi: lowl/v1
```

**`enabled`** is the master switch; a disabled lane contributes nothing to the bundle and its `kconfig_requires` are not asserted. **`source`** MUST reference a verified `sources` entry — there is no "download the JDK at image time" path, because a runtime payload is executable code with the same supply-chain standing as the kernel itself. **`version`** is pinned and recorded; **`abi`** is the contract identifier that services and cppux plugins bind against, and it is the field `gen_desktop` and `gc_codegen.py` check when wiring a component to a personality. An ABI mismatch between a generated component and its declared lane is caught at `codegen`, not at runtime on the target.

**`sealed: true`** routes the lane payload through `gcgen` during the `seal` stage, producing a `.gc` component whose decryption is bound to `meta.id` and the bundle manifest digest (Part IV). This is how a runtime becomes tamper-evident and non-replayable into a different product. Sealing costs startup time proportional to payload size; for large JVM images, seal the *application* components and leave a verified-but-unsealed runtime if your threat model permits, and record that decision in `policies`.

**`kconfig_requires`** lists symbols the lane needs; the orchestrator adds these as implicit `assert` entries at `configure`. This is the concrete link between the kernel and the managed lanes: `binfmt_misc` for transparent execution, `memfd_create` for in-memory sealed payload staging, `seccomp` for the sandbox. If a fragment disables one of them, you get a configure-time failure naming the lane rather than a runtime failure naming a syscall.

**Lane-specific options.** For `jvm`, **`image.kind`** is `full`‖`jlink`‖`jre`; `jlink` with an explicit `modules` list is strongly recommended because it produces a tens-of-megabytes payload instead of hundreds, and the module list is validated against the application's declared requirements at `codegen`. **`image.compress`** and **`flags`** are recorded into the personality's launch contract. For `llvm`, **`jit.engine`** is `orc`‖`mcjit` (ORC is the supported path), **`opt`** is the optimization level for runtime compilation, **`target_triples`** bounds what the embedded JIT can emit, and **`bitcode.embed`** decides whether components ship as bitcode (portable, JIT-compiled at load) or as precompiled objects (faster start, arch-locked). For `msil`, **`aot`** controls ahead-of-time compilation; `mode: tiered` matches the runtime's own tiering and is the sensible default. The `lowl` lane is experimental and gated exactly as the `lowl` toolchain is.

### 10.2 Personalities

```yaml
runtime:
  personalities:
    - id: telemetry-jvm
      lane: jvm
      entry: "com.amatarazzo.telemetry.Main"
      classpath: ["components/telemetry.jar"]
      services: [telemetry]
      requires: [connections.mapdb-main, datapoints.gpu_temp]
      isolation: strict
      sealed: true
    - id: policy-llvm
      lane: llvm
      entry: "policy_main"
      bitcode: ["components/policy.bc"]
      services: [system-jit]
      isolation: strict
    - id: desktop-shell
      lane: native
      abi: cppux/v2
      entry: gen_desktop
      services: [kiosk-shell]
```

**`lane`** selects the runtime; `native` is always available and means a compiled C++ component (typically a cppux plugin). **`entry`** is lane-specific: a Java main class, an LLVM symbol, a .NET entry point, or a binary name. **`classpath`/`bitcode`/`assemblies`** are the payload references, resolved into bundle-relative paths. **`services`** binds the personality to service definitions from Part III, and **`requires`** declares the connections and datapoints it needs — these are typed refs and are validated for existence, kind, and direction at `resolve`, which means a personality cannot be wired to a datapoint that does not exist or that flows the wrong way.

**`isolation`** is `none`‖`standard`‖`strict` and selects a sandbox profile applied by the composed service unit: `strict` implies seccomp, no network unless a connection explicitly grants it, read-only rootfs, a private tmpfs, and dropped capabilities. **`sealed`** at the personality level seals the *application* payload independently of the lane, which is the usual choice.

### 10.3 Isolation and bridging

```yaml
runtime:
  isolation:
    sandbox: strict
    seccomp: profiles/managed-strict.json
    memory_max: 2G
    cpu_weight: 100
    tasks_max: 512
    network: deny-unless-declared
  bridge:
    cppux_abi: cppux/v2
    plugin_dir: runtime/plugins
    symbol_visibility: hidden
    version_script: abi/cppux.map
  verify:
    require_signature: true
    keyring: keys/internal.pgp
```

**`isolation`** sets defaults inherited by every personality; **`network: deny-unless-declared`** is the important one — a managed personality gets no network access unless a `connections` entry it references grants it, which makes network exposure an auditable property of the document rather than an emergent property of the code. **`bridge`** governs how generated components reach the cppux runtime: `cppux_abi` MUST match the `abi` declared by the `gen_desktop` document consuming the bundle (a mismatch is refused at `image` handoff), `symbol_visibility: hidden` plus a `version_script` keeps the plugin surface minimal and ABI-stable, which is exactly what the cppux plugin contract requires.

**`verify.require_signature`** applies to lane payloads that arrive as prebuilt archives; combined with the `sources` digest pin, it gives two independent bindings. Under `sec/cnsa2` the keyring and algorithm floors from Part I §6.3 apply here as well.

### 10.4 Samples

**A. Desktop with a JVM telemetry lane and a native cppux shell.**

```yaml
runtime:
  default_lane: native
  lanes:
    jvm:
      enabled: true
      source: jdk-21-jlink
      version: "21.0.5"
      abi: jni/v1
      image: { kind: jlink, modules: [java.base, java.logging, jdk.unsupported], compress: zip-6 }
      flags: ["-XX:+UseZGC", "-XX:MaxRAMPercentage=40"]
      sealed: true
  personalities:
    - id: telemetry-jvm
      lane: jvm
      entry: "com.amatarazzo.telemetry.Main"
      classpath: ["components/telemetry.jar"]
      services: [telemetry]
      requires: [connections.mapdb-main]
      isolation: strict
    - id: desktop-shell
      lane: native
      abi: cppux/v2
      entry: gen_desktop
  isolation: { sandbox: strict, memory_max: 1G, network: deny-unless-declared }
  bridge: { cppux_abi: cppux/v2, symbol_visibility: hidden, version_script: abi/cppux.map }
```

**B. Edge node with an LLVM policy lane feeding the System JIT.**

```yaml
runtime:
  lanes:
    llvm:
      enabled: true
      source: llvm-runtime-18
      abi: llvm-c/v2
      jit: { engine: orc, opt: 2, target_triples: ["${param.target_arch}"] }
      bitcode: { embed: true, strip_source: true }
      sealed: true
  personalities:
    - id: policy-llvm
      lane: llvm
      entry: policy_main
      bitcode: ["components/policy.bc"]
      services: [system-jit]
      requires: [connections.ebpf-maps, datapoints.load_avg]
      isolation: strict
  isolation: { sandbox: strict, cpu_weight: 50, tasks_max: 128 }
jit:
  enabled: true            # Part IV
```

**C. Polyglot build server carrying all three lanes.**

```yaml
runtime:
  lanes:
    jvm:  { enabled: true, source: jdk-21-full, version: "21.0.5", abi: jni/v1, image: { kind: full }, sealed: false }
    llvm: { enabled: true, source: llvm-runtime-18, abi: llvm-c/v2, jit: { engine: orc, opt: 2 } }
    msil: { enabled: true, source: coreclr-8, version: "8.0.11", abi: clr/v4, aot: { enabled: false, mode: tiered } }
  isolation: { sandbox: standard, memory_max: 8G, network: allow }
  verify: { require_signature: true, keyring: keys/internal.pgp }
```

### 10.5 Error catalog (Part II stages)

| Code | Stage | Meaning | First action |
|---|---|---|---|
| `GK-BUILD-001` | build | Toolchain version outside bounds | Pin a `toolchain` source in range |
| `GK-BUILD-002` | build | `cross_compile`/`arch` inconsistency | Derive both from `param.target_arch` |
| `GK-BUILD-003` | build | LTO/CFI requested with GCC | Switch to `clang-lto` or disable CFI |
| `GK-BUILD-004` | build | `debug_info: none` with `jit` enabled | Use `btf` or `reduced`+BTF |
| `GK-BUILD-005` | build | Size or symbol check failed | Read `checks`; prune fragments |
| `GK-BUILD-006` | build | Reproducibility violation named | Apply the suggested fragment |
| `GK-BUILD-007` | build | Two matrix cells share `out` | Use `${var.objdir}` |
| `GK-MOD-001` | modules | Signing algo/cert mismatch | Align `signing.algo` with the certificate |
| `GK-MOD-002` | modules | `host_only` on a cross build | Set `host_only: false` |
| `GK-MOD-003` | modules | Boot-critical driver missing from initramfs | Add to `drivers_add` |
| `GK-MOD-004` | modules | Out-of-tree ABI window exceeded | Rebuild or widen `abi_window` deliberately |
| `GK-MOD-005` | modules | Compression unsupported by config | Enable the matching `CONFIG_MODULE_COMPRESS_*` |
| `GK-RT-001` | runtime | Lane payload unverified | Add digest + signature to the source |
| `GK-RT-002` | configure | Lane `kconfig_requires` unmet | Enable the named symbols |
| `GK-RT-003` | codegen | Component/personality ABI mismatch | Align `bridge.cppux_abi` with gen_desktop |
| `GK-RT-004` | runtime | Experimental lane under stable channel | Unlock via policy or change channel |

---

# gen_kernel — Production Manual

## Part III — Services, Connections, and Data Points

**Schema:** `genkernel/v1` · **Stages covered:** `codegen`, `compose`, and the table layer consumed by `publish`

*Continues from Parts I–II. This part documents the data fabric: the three interlocking section families that turn a kernel bundle into a running system with observable, typed state.*

---

## 11. The wiring model (read this first)

Three concepts do all the work in this part, and keeping them straight is the difference between a document that reads cleanly and one that fights you.

A **connection** is a *transport*: how bytes or values move. It knows nothing about meaning. `sysfs` is a connection; so is a MapDB handle, a TLS socket, or the in-process cppux ABI bridge.

A **datapoint** is a *typed, named signal with a direction and a binding*. It knows nothing about transport mechanics. `gpu_temp` is a datapoint: a float, in degrees Celsius, flowing inward, bound to a path on the `sysfs` connection, sampled at 1 Hz, retained 30 days.

A **service** is an *executable thing with a lifecycle* that consumes and exposes datapoints over connections. `telemetry` is a service.

```
        ┌─────────────┐   bind    ┌──────────────┐  expose   ┌─────────────┐
        │ connection  │◄──────────│  datapoint   │◄──────────│   service   │
        │  (transport)│           │ (typed value)│           │ (lifecycle) │
        └─────────────┘           └──────────────┘           └─────────────┘
               │                         │                          │
               │                         │ persist                  │ abi
               ▼                         ▼                          ▼
        ┌─────────────┐           ┌──────────────┐           ┌─────────────┐
        │  container  │──────────►│    table     │◄──────────│  component  │
        │  (facade)   │  hydrate  │ (GenContainer)│  generate │ (gc_codegen)│
        └─────────────┘           └──────────────┘           └─────────────┘
```

**Direction rules are enforced at `resolve`.** A datapoint declared `direction: in` is read-only from the system's perspective; a service may `consume` it but may not `expose` it as an output. A datapoint declared `out` is produced by exactly one service (multiple producers is `GK-DP-004`) and may be consumed by many. `inout` is a configuration point: readable and writable, with an explicit write authorization policy. These rules are what make `gen_kernel.py show --graph` a trustworthy diagram rather than a suggestive one.

**Network exposure is declared, never emergent.** Part II §10.3 established `runtime.isolation.network: deny-unless-declared`. The concrete meaning: a service gets network access only if it references a `connections` entry whose transport is networked, and that connection's `grant` names the service. A service that opens a socket without a declaring connection is sandbox-denied at runtime and flagged at `compose` by static inspection of the component's declared capabilities.

---

## 12. `services` — data-component services

`services` is a named list (merges by `id`, per Part I §2.2). Each entry becomes a composed unit produced by `gen_data_component` during the `compose` stage, plus an ABI descriptor consumed by `gc_codegen.py` during `codegen`.

### 12.1 Full option surface

```yaml
services:
  - id: telemetry
    doc: "Collects hardware telemetry and persists it to the main container."
    state: present
    kind: data-component
    runtime: jvm
    personality: telemetry-jvm
    abi: jni/v1
    component: telemetry-core

    requires: [connections.sysfs, connections.mapdb-main]
    wants:    [connections.udb-main]
    after:    [services.system-jit]
    before:   [services.publish-gw]
    binds_to: [services.system-jit]
    conflicts: []

    datapoints:
      consume: [gpu_temp, battery_pct, pkg_temp]
      expose:  [telemetry_rate, telemetry_health]
      sample_rate: 10Hz
      buffer: { depth: 4096, policy: drop-oldest }

    connections:
      serve: []
      bind:  [sysfs, mapdb-main]

    tables: [containers.main.tables.telemetry]

    lifecycle:
      startup_timeout: 30s
      shutdown_timeout: 15s
      notify: ready
      watchdog: 20s

    restart: on-failure
    restart_delay: 2s
    restart_burst: { limit: 5, window: 60s }

    health:
      kind: datapoint
      point: telemetry_health
      interval: 10s
      timeout: 3s
      threshold: 3
      on_fail: restart

    limits:
      memory_max: 512M
      cpu_weight: 100
      tasks_max: 256
      fd_max: 4096
      io_weight: 100

    sandbox: strict
    identity: { user: gk-telemetry, dynamic_user: false }
    state_dir: telemetry
    log: { target: journal, level: info }

    env:
      GK_PROFILE: "${label.use.*}"
    secrets: ["${param.telemetry_signing_key}"]

    scheduling:
      nice: 5
      cpu_affinity: "0-3"
      sched_policy: other

    install: { enabled: true, wanted_by: multi-user }
    when: "!label.use.kiosk"
```

### 12.2 Identity and kind

**`id`** is the service identity and MUST match `[a-z][a-z0-9-]{2,40}`. It becomes the unit name (`gk-<meta.id>-<service.id>`), the ABI descriptor filename, the GenContainer permission principal, and the log stream identifier. Because it appears in all four places, renaming a service is a breaking change across the factory; use `doc` for display text and keep `id` stable.

**`kind`** selects the composition template. `data-component` (the default) is a long-running process built by `gc_codegen.py` from a `components` entry — this is the normal case for anything that reads or writes datapoints. `daemon` is a plain long-running process with no generated component, used for third-party binaries. `oneshot` runs to completion and is ordered before dependents; use it for initialization like provisioning a table schema. `timer` is a periodically-triggered oneshot with a `schedule` (typed `cron` or a `duration` interval). `socket-activated` starts on first connection to a declared `serve` endpoint, which is the right choice for rarely-used administrative services. `plugin` is not a process at all — it is a cppux plugin loaded into the desktop shell's address space, and most lifecycle options are meaningless for it (the orchestrator rejects them rather than ignoring them).

**`state`** is `present`‖`absent`. Setting `absent` in a profile removes the service entirely, including its datapoint exposures, which then become dangling references unless the consuming services are also removed or guarded. `gen_kernel.py lint` reports the resulting dangling refs before you run anything.

### 12.3 Runtime binding

**`runtime`** is `native`‖`cppux`‖`jvm`‖`llvm`‖`msil`‖`lowl`. `native` means a compiled C++ binary; `cppux` means a component hosted by the cppux runtime (either a plugin or a cppux application service). The managed values MUST correspond to an enabled lane in `runtime.lanes` (Part II §10.1); referencing a disabled lane is `GK-SVC-002` with a one-line fix.

**`personality`** references a `runtime.personalities[].id` and inherits its entry point, payload, and isolation. Supplying both `personality` and `exec` is an error — a service has exactly one launch definition. **`abi`** declares the ABI contract version and is cross-checked against the personality's lane ABI and, for cppux components, against `runtime.bridge.cppux_abi`. This triangular check is what prevents the classic "plugin loads but every call crashes" failure.

**`component`** references a `components[].id` whose generated code implements this service. For `kind: daemon` it is omitted; for `kind: data-component` it is required. **`exec`** is the alternative for non-generated services: `argv` (a list, never a shell string), `working_dir`, and `env`. There is deliberately no `shell:` option — command strings are how injection bugs and non-reproducibility enter build systems.

### 12.4 Dependency ordering

**`requires`** is the hard dependency list and accepts refs of any kind: connections, datapoints, tables, and other services. A required connection that fails to establish prevents startup; a required datapoint that is not yet available delays startup up to `lifecycle.startup_timeout`. **`wants`** is the soft form: failure is logged, startup proceeds. Use `requires` for things the service genuinely cannot function without and `wants` for enrichment sources — the distinction matters during degraded boot.

**`after`/`before`** are ordering constraints only; they do not imply requirement. **`binds_to`** couples lifetimes: if the bound service stops, this one stops. **`part_of`** additionally propagates restarts. **`conflicts`** prevents simultaneous activation. Cycles across `after`/`before` are detected at `resolve` and reported as the full cycle path (`GK-SVC-003`), which is far easier to fix than a systemd ordering cycle discovered at boot.

The dependency graph is emitted to `plan.json` and rendered by `show --graph`. For a system with more than a dozen services, review that graph before the first build; it routinely reveals that a "small" telemetry service transitively requires half the system.

### 12.5 Datapoint wiring

**`datapoints.consume`** lists points the service reads; **`datapoints.expose`** lists points it produces. Every exposed point MUST declare this service as its producer (either implicitly by being listed here, or explicitly via the datapoint's `producer`), and every consumed point must be reachable — either produced by another service, bound to a connection, or persisted in a table.

**`datapoints.sample_rate`** is a service-level default for all consumed points that do not declare their own rate. It is typed `frequency` (Part I §4.2 quantity family; `10Hz`, `0.2Hz`, `1/min` all coerce to a float in hertz). A service-level rate higher than a point's declared `max_rate` is clamped with a warning rather than silently over-sampling a slow sensor.

**`datapoints.buffer`** controls the in-process queue between sampling and processing: `depth` (count), `policy` (`drop-oldest`‖`drop-newest`‖`block`‖`fail`). `drop-oldest` is right for telemetry where freshness matters; `block` is right for accounting where completeness matters and backpressure is acceptable; `fail` is right for safety-critical paths where a dropped sample must be a visible fault. Choosing this deliberately is the difference between a system that degrades gracefully and one that quietly loses data under load.

### 12.6 Endpoints

**`connections.serve`** names connections this service *listens on*; **`connections.bind`** names connections it *connects to*. The distinction is enforced against the connection's own `role` (§13): serving on a client-role connection is an error.

```yaml
    connections:
      serve: [admin-socket]
      bind:  [mapdb-main, sysfs]
    endpoints:
      - name: admin
        connection: admin-socket
        permissions: "0660"
        owner: gk-admin
        activation: socket
        max_connections: 8
```

**`endpoints`** elaborates a served connection with socket-specific settings: filesystem `permissions` and `owner` for unix sockets, `activation` (`socket` for socket-activated start, `none` for an always-listening service), and `max_connections` for backpressure. For networked listeners, the TLS and auth settings live on the connection, not here — one place to audit exposure.

### 12.7 Lifecycle, restart, and health

**`lifecycle.startup_timeout`** bounds how long the service may take to become ready; **`shutdown_timeout`** bounds graceful stop before SIGKILL. **`notify`** is `none`‖`ready`‖`simple`: `ready` means the service signals readiness explicitly (the generated component does this automatically after its datapoint bindings are established), and it is the correct choice for anything with dependents, because `simple` lets dependents start against a half-initialized service. **`watchdog`** enables a periodic liveness ping; generated components emit it from their main loop, and a missed ping triggers `health.on_fail`.

**`restart`** is `no`‖`on-failure`‖`always`‖`on-abnormal`. `on-failure` (the default from `defaults.services`) restarts on nonzero exit or signal but not on clean exit — correct for daemons. `always` is correct for a kiosk shell that must never stay down. `no` is correct for oneshots. **`restart_delay`** is the base delay; the orchestrator applies exponential backoff up to `restart_max_delay` (default 60s). **`restart_burst`** caps restarts within a window; exceeding it puts the service in a failed state rather than looping forever, which is what turns a crash-loop from a resource exhaustion event into an alertable condition.

**`health`** is richer than restart policy and is what you should configure for anything production. `kind` is `none`‖`heartbeat`‖`probe`‖`datapoint`. `heartbeat` uses the watchdog ping. `probe` runs a check — an HTTP GET against `endpoint`, a unix-socket ping, or an exec'd probe with an expected exit code. `datapoint` evaluates a boolean/state point (`point`) against an expected value, which is the most expressive form because the service can report semantic health rather than mere liveness. **`interval`**, **`timeout`**, and **`threshold`** (consecutive failures) define the detection window; **`on_fail`** is `restart`‖`stop`‖`alert`‖`ignore`. Note that a health check with `interval: 10s`, `timeout: 3s`, `threshold: 3` detects failure in 30–39 seconds; if your requirement is faster, tighten the interval rather than the threshold, because a threshold of 1 produces flapping.

### 12.8 Resources, sandbox, and identity

**`limits`** maps to cgroup controls: `memory_max` (bytesize; exceeding invokes the OOM killer within the service's cgroup, not system-wide), `memory_high` (soft throttle), `cpu_weight` (relative share, 1–10000), `cpu_max` (hard quota, e.g. `"200%"` for two cores), `tasks_max` (thread/process cap — the single best defense against fork bombs in a generated component), `fd_max`, `io_weight`, and `runtime_max` (wall-clock cap for oneshots). Set `memory_max` on every managed-lane service; a JVM with default heap sizing inside an unbounded cgroup will happily consume the machine.

**`sandbox`** is `none`‖`standard`‖`strict`‖`custom`, and expands into a concrete policy:

| Setting | `standard` | `strict` |
|---|---|---|
| Private tmpfs `/tmp` | yes | yes |
| Read-only rootfs | yes | yes |
| Protect kernel tunables | yes | yes |
| Protect kernel modules | yes | yes |
| Capability bounding set | drops `SYS_ADMIN`, `SYS_MODULE`, `SYS_RAWIO` | empty |
| Seccomp filter | default deny-list | allow-list from `seccomp` profile |
| Address families | `INET`, `INET6`, `UNIX` denied unless declared | `UNIX` only unless declared |
| Private devices | yes | yes |
| `NoNewPrivileges` | yes | yes |
| Writable paths | `state_dir` only | `state_dir` only, explicit |

**`sandbox_detail`** (used with `sandbox: custom`, or to amend a preset) exposes `seccomp` (a profile path), `capabilities_add`/`capabilities_drop`, `readonly_paths`, `readwrite_paths`, `private_tmp`, `protect_kernel_tunables`, `protect_kernel_modules`, `protect_clock`, `restrict_address_families`, `syscalls_allow`, and `device_allow`. Every addition is recorded in the bundle manifest's security section, so `gen_desktop` can produce an accurate security posture report for the image. A service that needs `CAP_SYS_ADMIN` is legal but is flagged prominently — treat that flag as a design review trigger, not noise.

**`identity`** sets `user`, `group`, `supplementary`, and `dynamic_user`. Dynamic users are excellent for stateless services (no persistent UID allocation, automatic cleanup) and wrong for anything with persistent state whose ownership must survive reinstall. **`state_dir`**, **`cache_dir`, `runtime_dir`**, and **`logs_dir`** name per-service directories created with correct ownership; they are the only writable locations under `strict`.

**`log`** sets `target` (`journal`‖`file`‖`both`‖`none`), `level`, `rate_limit`, and `structured` (JSON fields vs. text). Generated components emit structured logs with the service id, datapoint names, and correlation ids, which is what makes the `publish` layer's diagnostics useful.

### 12.9 Scheduling and the JIT hook

**`scheduling`** sets `nice`, `cpu_affinity` (typed `cpuset`), `io_class`, and `sched_policy` (`other`‖`batch`‖`idle`‖`fifo`‖`rr`‖`deadline`‖`ext`). The real-time policies require `rt/*` labels and appropriate `kconfig` support, and the orchestrator asserts `CONFIG_RT_GROUP_SCHED` consistency. `ext` hands the service's scheduling class to the sched_ext program declared in `jit` (Part IV) — this is the concrete mechanism by which the System JIT policy layer tailors scheduling per service rather than globally.

```yaml
    scheduling:
      sched_policy: ext
      jit_class: interactive        # named class in jit.sched_ext.classes
      cpu_affinity: "0-7"
```

**`jit_class`** references a class defined in `jit.sched_ext.classes`; an unknown class is `GK-SVC-006`. Using `sched_policy: ext` while `jit.enabled` is false is a hard error rather than a silent fallback to `other`, because a latency-critical service silently running under the wrong scheduler is exactly the kind of defect that ships.

### 12.10 Samples

**A. Native sysfs collector, strict sandbox, semantic health.**

```yaml
services:
  - id: hw-collector
    kind: data-component
    runtime: native
    component: hw-collector-core
    abi: cppux/v2
    requires: [connections.sysfs]
    datapoints:
      consume: [gpu_temp, pkg_temp, battery_pct]
      expose:  [collector_health, collector_rate]
      sample_rate: 1Hz
      buffer: { depth: 512, policy: drop-oldest }
    lifecycle: { notify: ready, startup_timeout: 10s, watchdog: 15s }
    restart: on-failure
    restart_burst: { limit: 5, window: 120s }
    health: { kind: datapoint, point: collector_health, interval: 5s, threshold: 3, on_fail: restart }
    limits: { memory_max: 128M, tasks_max: 32, fd_max: 512 }
    sandbox: strict
    identity: { dynamic_user: true }
    state_dir: hw-collector
    log: { target: journal, level: info, structured: true }
    install: { enabled: true, wanted_by: multi-user }
```

**B. Socket-activated administrative service with a unix endpoint.**

```yaml
connections:
  admin-socket:
    kind: unix
    role: server
    path: "/run/gk/admin.sock"
    auth: { mode: peer-credentials, allow_groups: [gk-admin] }

services:
  - id: admin-api
    kind: socket-activated
    runtime: native
    component: admin-api-core
    connections: { serve: [admin-socket] }
    endpoints:
      - { name: admin, connection: admin-socket, permissions: "0660", owner: gk-admin, activation: socket, max_connections: 8 }
    lifecycle: { notify: ready, startup_timeout: 5s, shutdown_timeout: 5s }
    limits: { memory_max: 256M, tasks_max: 64 }
    sandbox: strict
    sandbox_detail: { capabilities_add: [], readwrite_paths: ["/var/lib/gk/state"] }
    restart: no
    install: { enabled: true, wanted_by: sockets }
```

**C. Kiosk shell as a cppux plugin-hosted application service.**

```yaml
services:
  - id: kiosk-shell
    kind: plugin
    runtime: cppux
    abi: cppux/v2
    component: kiosk-ui
    requires: [connections.cppux-abi, tables.containers.main.tables.content]
    datapoints:
      consume: [content_version, display_state]
      expose:  [ui_ready]
    restart: always
    restart_delay: 1s
    limits: { memory_max: 1G, cpu_weight: 400 }
    sandbox: standard
    scheduling: { sched_policy: ext, jit_class: interactive, nice: -5 }
    install: { enabled: true, wanted_by: graphical }
    when: "label.use.kiosk || label.use.edge"
```

**D. Periodic maintenance oneshot with a timer.**

```yaml
services:
  - id: table-compaction
    kind: timer
    schedule: "0 3 * * *"
    runtime: native
    component: compaction-core
    requires: [connections.mapdb-main]
    tables: [containers.main.tables.telemetry]
    lifecycle: { startup_timeout: 10m }
    limits: { memory_max: 1G, io_weight: 50, runtime_max: 30m }
    sandbox: strict
    restart: no
    install: { enabled: true, wanted_by: timers }
```

---

## 13. `connections` — transports

`connections` is a map of named transport descriptors. Every transport shares a common option core and adds its own parameters. The common core is documented once here; the per-transport tables that follow list only what is additional.

### 13.1 Common core

```yaml
connections:
  mapdb-main:
    kind: mapdb
    role: client
    doc: "Primary embedded key/value and table store."
    when: "!label.use.kiosk"
    grant: [telemetry, table-compaction]
    timeouts: { connect: 5s, read: 2s, write: 2s, idle: 300s }
    retry: { attempts: 5, backoff: exponential, base: 200ms, max: 10s, jitter: true }
    pool: { min: 1, max: 8, idle_timeout: 60s }
    health: { kind: probe, interval: 30s, timeout: 2s, threshold: 3 }
    codec: { framing: length-prefixed, serialization: msgpack }
    tls: { min_version: "1.3", verify: strict }
    auth: { mode: none }
    observability: { metrics: true, trace: false }
```

**`kind`** selects the transport driver and determines which additional keys are legal. **`role`** is `client`‖`server`‖`peer` and is checked against how services use it (§12.6). **`grant`** is the authorization list: only named services may use this connection. It is the enforcement point for `deny-unless-declared` networking, and an empty list means "no service may use this," which makes an unused connection an obvious lint warning rather than a latent exposure.

**`timeouts`** are duration-typed and apply wherever the transport has the corresponding phase; irrelevant phases are rejected rather than ignored (a unix socket has no `connect` timeout in the TCP sense, and supplying one is an error). **`retry`** governs reconnection: `attempts` (0 means fail immediately), `backoff` (`fixed`‖`linear`‖`exponential`), `base`, `max`, and `jitter`. Jitter defaults true and SHOULD stay true for anything with multiple instances, to avoid synchronized reconnect storms.

**`pool`** applies to connection-oriented transports that support multiplexing; `min: 0` allows full lazy establishment, which is right for rarely-used administrative connections. **`health`** uses the same shape as service health but evaluates the transport rather than the process. **`codec`** sets framing and serialization for byte transports; it is meaningless for `sql`/`mapdb`/`abi` and rejected there.

**`tls`** and **`auth`** are documented per-transport because their legal modes differ substantially. The document-level default from Part I (`tls: {min_version: "1.3", verify: strict}`) applies to every TLS-capable transport. `verify: strict` requires a valid chain to a declared trust anchor with hostname verification; `ca-only` skips hostname checks (legal for pinned internal endpoints, flagged in the manifest); `none` disables verification and is refused under any `sec/*` label.

### 13.2 Transport catalog

| `kind` | Category | Typical use |
|---|---|---|
| `unix` | local IPC | administrative sockets, service-to-service |
| `fifo` / `pipe` | local stream | simple producer/consumer, init handoff |
| `tcp` / `tls` | network stream | raw protocols, internal services |
| `http` / `https` | network RPC | REST endpoints, health probes |
| `grpc` | network RPC | typed service contracts |
| `dbus` | desktop bus | shell integration, portal access |
| `mqtt` / `amqp` | messaging | edge telemetry, fan-out |
| `sql` | relational | external databases |
| `mapdb` | embedded KV/table | local persistence, offline-first |
| `udb` | Universal DB | federated/heterogeneous queries |
| `abi` | in-process | cppux parameter and symbol bridge |
| `sysfs` / `procfs` | kernel pseudo-FS | hardware telemetry, kernel state |
| `netlink` | kernel messaging | link/route/event subscription |
| `ebpf-map` | kernel shared memory | System JIT policy exchange |
| `vsock` | VM/host | guest↔host channels |
| `serial` | device | embedded consoles, sensors |
| `object` | object store | S3-compatible bulk artifacts |

### 13.3 Local transports

```yaml
connections:
  admin-socket:
    kind: unix
    role: server
    path: "/run/gk/admin.sock"
    abstract: false
    backlog: 16
    auth: { mode: peer-credentials, allow_uids: [0], allow_groups: [gk-admin] }
    permissions: "0660"

  init-pipe:
    kind: fifo
    role: peer
    path: "/run/gk/init.fifo"
    mode: "0600"
    buffer: 64KiB

  shell-abi:
    kind: abi
    role: peer
    bridge: cppux/v2
    library: runtime/plugins/libcppux_core.so
    symbol_prefix: "cppux_"
    calling_convention: cdecl
    thread_model: apartment
    grant: [kiosk-shell, desktop-shell]
```

**`unix`** is the workhorse. **`path`** is the socket location; **`abstract`** uses the Linux abstract namespace (no filesystem entry, no permission control — legal only when `auth.mode: peer-credentials` is set, since otherwise there is no access control at all). **`backlog`** bounds pending connections. **`auth.mode: peer-credentials`** uses `SO_PEERCRED` and is the correct authentication for local administrative sockets; `allow_uids`/`allow_groups`/`allow_pids` form the allowlist. `permissions` and `owner` on the *endpoint* (§12.6) control filesystem access; both layers must permit a caller.

**`abi`** is the in-process bridge and is unlike every other transport: there is no serialization, no socket, and no network. **`bridge`** names the ABI contract (`cppux/v2`), **`library`** the hosting object, **`symbol_prefix`** the exported symbol namespace, **`calling_convention`** and **`thread_model`** the invocation rules. `thread_model: apartment` means calls are marshalled to the owning thread (safe, required for GUI-touching parameters); `free` means the component guarantees thread safety and calls run inline. Getting this wrong produces intermittent GUI corruption, so the orchestrator cross-checks it against the cppux plugin's declared model at `codegen` and refuses a mismatch.

### 13.4 Kernel-facing transports

```yaml
connections:
  sysfs:
    kind: sysfs
    role: client
    root: /sys
    allow_paths:
      - "/class/drm/**"
      - "/class/power_supply/**"
      - "/class/hwmon/**"
      - "/devices/system/cpu/**"
    deny_paths: ["**/uevent", "**/*_store"]
    read_only: true
    cache: { ttl: 250ms, negative_ttl: 1s }
    grant: [hw-collector, power-policy]

  kernel-events:
    kind: netlink
    role: client
    family: kobject_uevent
    groups: [link, cpu, thermal]
    buffer: 1MiB
    on_overflow: resync
    grant: [hw-collector]

  ebpf-maps:
    kind: ebpf-map
    role: peer
    pin_root: /sys/fs/bpf/gk
    maps:
      load_avg:   { type: array, key: u32, value: u64, entries: 8 }
      sched_stats:{ type: percpu_hash, key: u32, value: "struct sched_stat", entries: 1024 }
    access: read-write
    grant: [system-jit, policy-llvm]
    requires_kconfig: [CONFIG_BPF_SYSCALL, CONFIG_DEBUG_INFO_BTF]
```

**`sysfs`** and **`procfs`** are pseudo-transports that read kernel-exported files. They are deliberately constrained: **`allow_paths`** and **`deny_paths`** are globs relative to `root`, evaluated deny-first, and **`read_only: true`** (the default, and forced under `strict` sandbox unless explicitly relaxed) prevents writes to tunables. This matters because an unrestricted sysfs connection is effectively a kernel-configuration write primitive; a telemetry service has no business having one. **`cache.ttl`** avoids re-reading the same pseudo-file for every datapoint sampled from it, which is a real cost at high sample rates — a hundred points at 10 Hz against a slow hwmon chip can dominate a core without caching.

**`netlink`** subscribes to kernel event families. **`family`** selects the protocol (`kobject_uevent`, `route`, `generic`, `audit`, `connector`), **`groups`** the multicast groups, **`buffer`** the receive buffer, and **`on_overflow`** the recovery policy (`resync` re-reads current state after a dropped-event overflow, `drop` continues, `fail` faults the service). `resync` is almost always right: netlink overflows are normal under load and the correct response is to reconcile state, not to pretend no events were lost.

**`ebpf-map`** is the shared-memory channel between userspace policy and the in-kernel JIT layer. **`pin_root`** is the BPF filesystem pin directory, **`maps`** declares each map's type and shape, and **`access`** bounds direction. Map declarations here are cross-checked against the programs in `jit` (Part IV): a map declared with a different value size than the program expects is `GK-CONN-007` at `resolve`, not a verifier rejection at load. **`requires_kconfig`** adds implicit configure assertions, exactly as lane requirements do.

### 13.5 Data-store transports

```yaml
connections:
  mapdb-main:
    kind: mapdb
    role: client
    path: "/var/lib/gk/main.mapdb"
    engine: { storage: mmap, checksum: crc32c, compression: lz4 }
    durability: { sync: periodic, interval: 5s, wal: true }
    transactions: true
    concurrency: { mode: mvcc, readers: 8, writers: 1 }
    create_if_missing: true
    grant: [telemetry, table-compaction, publish-gw]

  udb-main:
    kind: udb
    role: client
    catalog: "catalogs/main.udb.yaml"
    federation:
      - { name: local, backend: mapdb, connection: mapdb-main }
      - { name: warehouse, backend: postgres, connection: warehouse-sql }
    pushdown: true
    query_timeout: 30s
    grant: [reporting]

  warehouse-sql:
    kind: sql
    role: client
    driver: postgres
    uri: "postgresql://db.internal:5432/gk"
    auth: { mode: secret, secret: "${param.warehouse_dsn_secret}" }
    tls: { min_version: "1.3", verify: strict, ca: certs/internal-ca.pem }
    pool: { min: 2, max: 16, idle_timeout: 120s }
    statement_timeout: 20s
    read_only: true
    grant: [reporting]
```

**`mapdb`** is the embedded store and the default persistence target for datapoints. **`path`** is the database file; **`engine`** tunes storage (`mmap`‖`file`), checksum algorithm, and compression. **`durability.sync`** is `always`‖`periodic`‖`none`: `always` fsyncs every commit (safest, slowest), `periodic` batches at `interval` (the pragmatic default for telemetry, where losing five seconds of samples is acceptable), `none` is for caches you can rebuild. **`wal`** enables write-ahead logging and is strongly recommended whenever `sync` is not `always`. **`concurrency.mode`** is `mvcc`‖`lock`; MVCC allows concurrent readers with one writer and is the right choice for a telemetry pipeline. **`create_if_missing`** should be `false` for production databases provisioned by a oneshot, so an accidental path typo produces an error instead of an empty database that looks like data loss.

**`udb`** is the Universal DB federation layer. **`catalog`** points at the schema/catalog definition; **`federation`** names the backing stores and maps each to a connection. **`pushdown`** allows predicates and projections to be pushed into backends that support them, which is the difference between fetching a million rows to filter ten and filtering at the source. **`query_timeout`** bounds federated queries, which can otherwise hang on the slowest backend. Federated joins across backends are supported but are executed in the facade — declare them deliberately and check the plan with `show --query-plan`.

**`sql`** connects to an external relational database. **`driver`** is `postgres`‖`mysql`‖`sqlite`‖`mssql`‖`odbc`; **`uri`** is the connection string with credentials **omitted** (they belong in `auth.secret`). **`auth.mode: secret`** takes a `ref<secret>` handle; inline passwords in `uri` are rejected by `policies.secrets.deny_inline`. **`read_only: true`** enforces a read-only session, which is the correct posture for a reporting connection and is asserted rather than merely requested — the orchestrator issues the appropriate session statement and verifies it took effect.

### 13.6 Network and messaging transports

```yaml
connections:
  internal-api:
    kind: https
    role: client
    base_url: "https://api.internal:8443"
    tls:
      min_version: "1.3"
      verify: strict
      ca: certs/internal-ca.pem
      client_cert: certs/gk-client.pem
      client_key: "${param.client_key_secret}"
      alpn: [h2, http/1.1]
    auth: { mode: mtls }
    http: { version: "2", keepalive: true, max_idle: 8, compression: gzip }
    retry: { attempts: 3, backoff: exponential, base: 500ms, max: 5s, retry_on: [502, 503, 504] }
    grant: [reporting]

  edge-bus:
    kind: mqtt
    role: client
    uri: "mqtts://broker.internal:8883"
    client_id: "gk-${meta.id}"
    topics:
      publish: ["gk/${meta.id}/telemetry/#"]
      subscribe: ["gk/${meta.id}/cmd/#"]
    qos: 1
    clean_session: false
    keepalive: 30s
    auth: { mode: mtls }
    tls: { min_version: "1.3", verify: strict, ca: certs/internal-ca.pem }
    grant: [telemetry]

  guest-channel:
    kind: vsock
    role: server
    cid: any
    port: 5555
    auth: { mode: token, secret: "${param.vsock_token}" }
    grant: [guest-agent]
```

**`https`** adds `base_url`, `http` (version, keepalive, idle pool, compression), and `retry.retry_on` (status codes eligible for retry — retrying a 500 is usually wrong because it may indicate a partially-applied write; retrying 503 is usually right). **`tls.client_cert`/`client_key`** enable mTLS, with the key always a secret handle. **`alpn`** bounds protocol negotiation.

**`mqtt`** adds `client_id` (MUST be unique per instance; the `${meta.id}` idiom guarantees it), `topics.publish`/`topics.subscribe` (which double as an authorization allowlist — the broker ACL and the local declaration should match, and `compose` warns when the local declaration is broader), `qos` (0/1/2), `clean_session`, and `keepalive`. `clean_session: false` with `qos: 1` gives at-least-once delivery with durable subscription, which is what edge telemetry usually wants.

**`vsock`** carries guest↔host traffic without networking; `cid` and `port` address the channel, and because vsock has no inherent authentication, `auth` is **required** — an unauthenticated vsock listener is rejected at `resolve`.

### 13.7 Samples

**A. Minimal offline appliance: sysfs + embedded store only.**

```yaml
connections:
  sysfs:
    kind: sysfs
    role: client
    allow_paths: ["/class/hwmon/**", "/class/power_supply/**"]
    read_only: true
    cache: { ttl: 1s }
    grant: [hw-collector]
  local-store:
    kind: mapdb
    role: client
    path: "/var/lib/gk/edge.mapdb"
    engine: { storage: mmap, compression: lz4 }
    durability: { sync: periodic, interval: 10s, wal: true }
    grant: [hw-collector, kiosk-shell]
```

**B. Reporting node federating local and warehouse data.**

```yaml
connections:
  mapdb-main: { kind: mapdb, role: client, path: "/var/lib/gk/main.mapdb", grant: [reporting] }
  warehouse-sql:
    kind: sql
    role: client
    driver: postgres
    uri: "postgresql://db.internal:5432/gk"
    auth: { mode: secret, secret: "${param.warehouse_dsn_secret}" }
    tls: { verify: strict, ca: certs/internal-ca.pem }
    read_only: true
    pool: { max: 8 }
    grant: [reporting]
  udb-main:
    kind: udb
    role: client
    catalog: catalogs/main.udb.yaml
    federation:
      - { name: local, backend: mapdb, connection: mapdb-main }
      - { name: warehouse, backend: postgres, connection: warehouse-sql }
    pushdown: true
    query_timeout: 30s
    grant: [reporting]
```

---

## 14. `datapoints` — typed signals

A datapoint is the smallest unit of meaning in the system. Everything observable, configurable, or persistable is one.

### 14.1 Full option surface

```yaml
datapoints:
  gpu_temp:
    doc: "Primary GPU edge temperature."
    kind: gauge
    type: float
    direction: in
    unit: degC
    range: { min: -40, max: 125 }
    precision: 1
    scale: 0.001
    offset: 0
    clamp: true
    deadband: 0.5
    sample_rate: 1Hz
    max_rate: 10Hz
    aggregation: avg
    window: 5s
    quality: { stale_after: 30s, on_stale: hold }
    persistence: mapdb
    connection_ref: mapdb-main
    retention: 30d
    history: { depth: 86400, resolution: 1s, downsample: { to: 1m, after: 7d, fn: avg } }
    bind:
      connection: sysfs
      path: "/sys/class/drm/card0/device/hwmon/*/temp1_input"
    transform:
      - { op: cast, to: float }
      - { op: scale, factor: 0.001 }
      - { op: clamp, min: -40, max: 125 }
    labels: { subsystem: gpu, vendor: amd }
    alarm:
      thresholds: [{ above: 95, severity: critical }, { above: 85, severity: warning }]
      hysteresis: 3
      emit_event: gpu_thermal_event
```

### 14.2 Identity, kind, and type

**`kind`** classifies the signal semantically and determines what operations are legal:

| `kind` | Meaning | Legal operations |
|---|---|---|
| `gauge` | instantaneous value that may go up or down | scale, clamp, deadband, aggregate, alarm |
| `counter` | monotonically increasing total | rate, delta, reset-detection |
| `histogram` | distribution across buckets | percentile, bucket merge |
| `state` | enumerated discrete state | transition detection, on_change |
| `event` | discrete occurrence, no current value | throttle, dedupe, routing |
| `config` | operator-settable parameter | write authorization, validation |
| `blob` | opaque bytes | size bound, hashing, sealing |
| `series` | ordered sequence of samples | window, downsample, resample |
| `table` | row-shaped payload | join, project, persist to a table |

**`type`** is the value type from Part I §4.2 (`float`, `int`, `bool`, `string`, `bytes`, `enum`, `struct`, or a named struct). `kind` and `type` are checked for compatibility: a `counter` of type `bool` is rejected, a `state` requires an `enum` type or an explicit `states` list, a `histogram` requires `buckets`.

**`direction`** is `in`‖`out`‖`inout` and follows the rules in §11. **`producer`** names the producing service for `out`/`inout` points; when omitted it is inferred from the single service that lists the point in `datapoints.expose`, and ambiguity is an error.

### 14.3 Value shaping

**`unit`** is a unit string; the orchestrator knows a canonical set (`degC`, `K`, `V`, `A`, `W`, `J`, `Hz`, `rpm`, `%`, `bytes`, `bytes/s`, `s`, `ms`, `Pa`, `lux`, `dBm`, `count`, `1`) and permits custom units with `unit_custom: true`. Units participate in validation: binding a point declared `bytes` to a source that yields `degC` produces a warning with both units, which catches an enormous class of "wrong sysfs file" bugs.

**`range`** bounds the legal value; out-of-range samples are handled per `on_range` (`clamp`‖`drop`‖`fault`‖`mark-quality`). **`scale`** and **`offset`** apply the affine transform `value * scale + offset` — the canonical case being a hwmon temperature reported in millidegrees, hence `scale: 0.001`. **`clamp: true`** clamps to `range` after scaling. **`precision`** rounds for display and storage (it does not affect internal computation). **`deadband`** suppresses emission when the change from the last emitted value is smaller than the threshold; it is the single most effective tool for reducing telemetry volume and storage churn on noisy analog sensors, and it should be set on essentially every hardware gauge.

**`transform`** is an ordered pipeline (§14.6) applied before shaping. Prefer expressing shaping with the dedicated options (`scale`, `clamp`, `deadband`) and reserve `transform` for genuinely structural work; the dedicated options are visible in reports and manifests, whereas pipeline steps are opaque to a casual reader.

### 14.4 Time, aggregation, and quality

**`sample_rate`** is the default polling frequency (typed `frequency`); **`max_rate`** bounds how fast any consumer may request. Event-driven points bound to `netlink` or `ebpf-map` may omit `sample_rate` entirely and set `trigger: on-change`.

**`aggregation`** (`avg`‖`min`‖`max`‖`last`‖`sum`‖`first`‖`p50`‖`p95`‖`p99`‖`count`) combined with **`window`** produces a smoothed output: a 1 Hz raw sensor with `aggregation: avg, window: 5s` emits a five-second moving average at 1 Hz. For counters, `aggregation: rate` is not a value here — use a `transform` `rate` step, which handles wrap and reset correctly.

**`quality`** defines staleness: **`stale_after`** is the age beyond which a sample is no longer trustworthy, and **`on_stale`** is `hold` (keep last value, mark stale), `null` (emit null), `last` (keep last value, do not mark), or `error` (fault the consuming service). `hold` is the right default for UI display; `error` is right for a control loop that must not act on stale input. Every emitted sample carries a quality flag, and the table schema (§16) persists it, which means a downstream report can distinguish "the GPU was at 45 °C" from "we have not heard from the GPU in ten minutes."

### 14.5 Persistence, retention, and binding

**`persistence`** is `none`‖`mapdb`‖`udb`‖`file`‖`ring`. `none` keeps the point in memory only (correct for high-rate ephemeral signals); `ring` keeps a fixed-size in-memory ring (correct for sparklines); `mapdb`/`udb` persist to a store; `file` appends to a rotating file. **`connection_ref`** names the store connection when persistence is `mapdb`/`udb`. **`retention`** is a duration; the compaction service (§12.10 D) enforces it. **`history`** controls in-memory depth, resolution, and downsampling policy — `downsample: {to: 1m, after: 7d, fn: avg}` keeps a week of one-second data and then one-minute averages, which is the standard shape for a workstation telemetry store.

**`bind`** attaches the point to a source or sink. Its legal keys depend on the connection's `kind`:

| Connection kind | `bind` keys |
|---|---|
| `sysfs` / `procfs` | `path` (glob permitted; first match wins, recorded) |
| `mapdb` | `table` or `map`, `key`, optional `column` |
| `udb` / `sql` | `query` or `table`+`column`, `params`, `key` |
| `abi` | `symbol`, optional `getter`/`setter`, `signature` |
| `ebpf-map` | `map`, `key`, optional `field` for struct values |
| `netlink` | `group`, `filter`, `field` |
| `http`/`https`/`grpc` | `endpoint`/`method`, `json_path` or `field` |
| `mqtt`/`amqp` | `topic`, `json_path`, `qos` |
| `unix`/`tcp`/`tls` | `frame`, `field` |
| `serial` | `pattern` (regex with capture), `baud` inherited |

A glob `path` on sysfs is resolved once at startup and the concrete match is recorded in the manifest — this is what makes `hwmon*` paths stable across reboots in the report even when the kernel enumerates differently. If a glob matches nothing, `on_missing` (`fail`‖`skip`‖`null`) decides the outcome; `skip` is right for optional hardware, `fail` for required.

### 14.6 Transform pipeline vocabulary

Transforms are shared between datapoints and components (§15), and are the same engine `gc_codegen.py` compiles into C++.

| `op` | Purpose | Key parameters |
|---|---|---|
| `cast` | type conversion | `to`, `on_error` |
| `scale` / `offset` | affine shaping | `factor`, `value` |
| `clamp` / `round` | bounding, quantizing | `min`, `max`, `digits`, `mode` |
| `map` | value lookup / enumeration | `table`, `default` |
| `filter` | drop rows/samples | `expr` |
| `derive` / `expr` | computed field | `name`, `expr`, `type` |
| `rename` / `select` / `drop` | projection | `fields`, `pairs` |
| `regex_extract` | structured parse | `pattern`, `groups`, `to` |
| `json_path` | structured extraction | `path`, `to` |
| `split` / `flatten` | shape change | `on`, `depth`, `sep` |
| `join` | combine sources | `with`, `on`, `how` (inner/left/outer) |
| `aggregate` | group reduction | `by`, `fn`, `window` |
| `window` / `resample` | time shaping | `size`, `slide`, `to`, `fn` |
| `rate` / `delta` | counter math | `per`, `wrap`, `reset_detect` |
| `dedupe` / `sort` / `limit` | ordering, volume | `by`, `key`, `n` |
| `pivot` / `unpivot` | wide↔long | `index`, `columns`, `values` |
| `lookup` | enrich from a table | `table`, `key`, `fields` |
| `template` | string composition | `template`, `to` |
| `validate` | assertion | `expr`, `on_fail` |
| `hash` / `encode` | representation | `alg`, `to` (hex/base64) |
| `seal` | gcgen sealing | `suite`, `recipients`, `to` |

Steps execute in order; each step's output schema is type-checked against the next step's input at `codegen`, so a pipeline that projects away a field a later step needs fails at generation time with the step index and both schemas. This is the main reason to prefer pipelines over hand-written transformation code: the composition is checked.

### 14.7 Alarms and events

**`alarm.thresholds`** is a list of `{above|below|equals, severity, label}`; **`hysteresis`** prevents flapping by requiring the value to move back past the threshold by that margin before clearing; **`emit_event`** names an `event`-kind datapoint that receives transitions. Alarm evaluation happens in the producing service, so it works offline and does not depend on the publishing layer being up.

### 14.8 Samples

**A. Hardware gauge, complete and idiomatic.**

```yaml
datapoints:
  gpu_temp:
    kind: gauge
    type: float
    direction: in
    unit: degC
    scale: 0.001
    range: { min: -40, max: 125 }
    clamp: true
    deadband: 0.5
    precision: 1
    sample_rate: 1Hz
    max_rate: 10Hz
    aggregation: avg
    window: 5s
    quality: { stale_after: 30s, on_stale: hold }
    persistence: mapdb
    connection_ref: mapdb-main
    retention: 30d
    history: { depth: 86400, resolution: 1s, downsample: { to: 1m, after: 7d, fn: avg } }
    bind: { connection: sysfs, path: "/sys/class/drm/card0/device/hwmon/*/temp1_input", on_missing: skip }
    alarm:
      thresholds: [{ above: 95, severity: critical }, { above: 85, severity: warning }]
      hysteresis: 3
      emit_event: gpu_thermal_event
  gpu_thermal_event:
    kind: event
    type: struct
    direction: out
    producer: hw-collector
    persistence: mapdb
    connection_ref: mapdb-main
    retention: 90d
```

**B. Counter with correct rate math.**

```yaml
datapoints:
  net_rx_bytes:
    kind: counter
    type: int
    direction: in
    unit: bytes
    bind: { connection: procfs, path: "/net/dev", field: "rx_bytes" }
    sample_rate: 1Hz
    transform:
      - { op: rate, per: 1s, wrap: 64, reset_detect: true }
      - { op: derive, name: net_rx_bps, expr: "value * 8", type: float }
    persistence: ring
    history: { depth: 3600 }
  net_rx_bps:
    kind: gauge
    type: float
    direction: out
    unit: bytes/s
    producer: hw-collector
    persistence: none
```

**C. Writable configuration point with authorization.**

```yaml
datapoints:
  display_brightness:
    kind: config
    type: int
    direction: inout
    unit: "%"
    range: { min: 5, max: 100 }
    on_range: clamp
    producer: power-policy
    bind:
      connection: sysfs
      path: "/sys/class/backlight/*/brightness"
      write_scale: 0.01
    write:
      authorize: { services: [kiosk-shell, admin-api], groups: [gk-admin] }
      validate: "value >= 5"
      rate_limit: 2Hz
      audit: true
    persistence: mapdb
    connection_ref: mapdb-main
    retention: forever
```

**D. ABI-bound cppux parameter and an eBPF policy point.**

```yaml
datapoints:
  shell_theme:
    kind: config
    type: enum
    states: [light, dark, system]
    direction: inout
    producer: desktop-shell
    bind:
      connection: shell-abi
      symbol: cppux_param_theme
      getter: cppux_get_theme
      setter: cppux_set_theme
      signature: "int32_t (*)(int32_t)"
    write: { authorize: { services: [admin-api] }, audit: true }

  sched_latency_ns:
    kind: gauge
    type: int
    direction: in
    unit: s
    scale: 0.000000001
    trigger: on-change
    bind: { connection: ebpf-maps, map: sched_stats, key: 0, field: latency_ns }
    persistence: ring
    history: { depth: 4096 }
    deadband: 0.0005
```

**E. Table-shaped point from a federated query.**

```yaml
datapoints:
  hourly_summary:
    kind: table
    type: struct
    direction: out
    producer: reporting
    sample_rate: "1/h"
    bind:
      connection: udb-main
      query: |
        SELECT host, avg(gpu_temp) AS temp_avg, max(pkg_temp) AS pkg_max
        FROM local.telemetry JOIN warehouse.hosts USING (host)
        WHERE ts > now() - interval '1 hour'
        GROUP BY host
    transform:
      - { op: round, fields: [temp_avg, pkg_max], digits: 1 }
      - { op: sort, by: [host] }
    expose: { table: containers.main.tables.hourly_summary }
    persistence: udb
    connection_ref: udb-main
    retention: 365d
```

---

## 15. `components` — generated C++ and cppux plugins

`components` drives `gc_codegen.py`. Each entry declares **hybrid sources**, a **transformation pipeline**, and **outputs**; the generator emits C++20 data components, cppux ABI-compatible plugins, table payloads, and optionally CXScript handlers.

### 15.1 Full option surface

```yaml
components:
  - id: telemetry-core
    kind: data-component
    doc: "Telemetry collector and persister."
    language: c++20
    generator: gc_codegen.py
    abi: cppux/v2
    service: telemetry

    sources:
      - as: hw
        kind: datapoint
        refs: [gpu_temp, pkg_temp, battery_pct]
      - as: history
        kind: sql
        connection: mapdb-main
        query: "SELECT ts, value FROM telemetry WHERE ts > :since"
        params: { since: "${var.window_start}" }
      - as: config
        kind: abi
        connection: shell-abi
        symbol: cppux_param_telemetry_config
        signature: "const TelemetryConfig* (*)(void)"
      - as: catalog
        kind: file
        source: sensor-catalog
        format: json
        schema: schemas/sensors.json

    joins:
      - { left: hw, right: catalog, on: sensor_id, how: left }

    transform:
      - { op: filter, expr: "quality != 'stale'" }
      - { op: derive, name: temp_f, expr: "temp_c * 9 / 5 + 32", type: float }
      - { op: aggregate, by: [sensor_id], fn: avg, window: 60s }
      - { op: validate, expr: "temp_c BETWEEN -40 AND 125", on_fail: drop }

    output:
      schema:
        - { name: sensor_id, type: string, nullable: false }
        - { name: temp_c,    type: float,  unit: degC }
        - { name: temp_f,    type: float,  unit: degF }
        - { name: ts,        type: datetime }
      emit: [cpp, hpp, tables]
      namespace: "gk::telemetry"
      header_guard: pragma
      tables: [containers.main.tables.telemetry]

    plugin:
      enabled: false

    build:
      compilers: [g++, clang]
      platforms: [linux]
      standard: c++20
      flags: ["-Wall", "-Wextra", "-Wpedantic"]
      link: [mapdb, pthread]
      optimize: 2

    seal: { enabled: true, suite: cnsa2, recipients: [bundle] }
    tests: { golden: tests/telemetry-golden.json, unit: true }
    when: "!label.use.kiosk"
```

### 15.2 Kind, language, and outputs

**`kind`** is `data-component`‖`cppux-plugin`‖`service-lib`‖`cx-handler`‖`sealed`. `data-component` produces a standalone component with a service ABI. `cppux-plugin` produces a shared object implementing the cppux plugin ABI, loadable by the desktop runtime on any supported OS. `service-lib` produces a static/shared library linked into another component. `cx-handler` produces a CXScript handler whose body is stored in a GenContainer table (Part IV). `sealed` produces only a sealed artifact, with no unsealed intermediate published.

**`language`** currently accepts `c++20` (the supported default) and `c++23` (experimental). **`generator`** names the code generator; `gc_codegen.py` is the built-in and only supported value today, but the field exists so an alternative generator can be slotted in without a schema change.

**`output.emit`** selects artifacts: `cpp`, `hpp`, `cppux-plugin`, `tables`, `cx`, `cmake`, `pkgconfig`. **`output.schema`** is the emitted record shape and is the contract that downstream table definitions and datapoint bindings validate against — declaring it explicitly is strongly recommended, because otherwise it is inferred from the pipeline and a pipeline edit silently changes the table schema. **`namespace`**, **`header_guard`**, and **`symbol_prefix`** control the generated C++ surface.

### 15.3 Hybrid sources

This is the capability that makes the generator more than a template engine: a single component can combine **database queries**, **ABI-exposed parameters**, and **input files**, then transform them together.

**`kind: sql`** runs a query against a `sql`, `mapdb`, or `udb` connection. **`query`** is parameterized SQL with named placeholders; **`params`** binds typed values (never string interpolation into SQL — the generator emits bound parameters, so injection through a parameter value is structurally impossible). **`as`** names the result set for joins and transforms. **`row_type`** optionally declares the expected shape, checked against the query's metadata at generation time.

**`kind: abi`** reads a parameter exported by the cppux runtime. **`connection`** must be an `abi` connection, **`symbol`** the exported symbol, **`signature`** the C function signature, and **`marshal`** how the value crosses into C++ (`direct`, `copy`, `borrow`, `callback`). The generator emits the correct declaration and a checked call site; a signature mismatch against the cppux headers (imported as a `local-tree` source, Part I §6.4) is a generation error, not a runtime crash. **`thread_model`** must agree with the connection's (§13.3).

**`kind: file`** reads an input file from a verified `sources` entry. **`format`** is `json`‖`yaml`‖`csv`‖`tsv`‖`xml`‖`toml`‖`binary`‖`protobuf`; **`schema`** validates structure; **`record_path`** selects the row node in hierarchical formats; **`encoding`** and **`csv`** (delimiter, header, quoting) handle text formats. Binary formats require a `layout` declaration.

**`kind: datapoint`** binds live signals via `refs`, giving the component a streaming input rather than a batch one. **`kind: table`** reads an existing GenContainer table via `ref`. **`kind: const`** supplies inline literal rows, useful for tests and small lookup tables.

**`joins`** combines named sources before the pipeline: `left`, `right`, `on` (field or field pair list), `how` (`inner`‖`left`‖`right`‖`outer`‖`cross`). Join keys are type-checked; joining a `string` sensor id to an `int` one is a generation error with both declared types shown.

### 15.4 Cross-platform build chain

```yaml
    build:
      compilers: [g++, clang, msvc]
      platforms: [linux, windows, macos]
      standard: c++20
      arch: [x86_64, arm64]
      flags: ["-Wall", "-Wextra"]
      flags_msvc: ["/W4", "/permissive-"]
      defines: { GK_COMPONENT_ID: "telemetry-core" }
      link: [mapdb, pthread]
      link_windows: [advapi32]
      optimize: 2
      lto: thin
      runtime_link: static
      generator_backend: cmake
      abi_check: true
```

**`compilers`** and **`platforms`** define the build matrix for the *component*, independent of the kernel matrix. The orchestrator maps each platform to its viable compilers (`g++`/`clang` on Linux, `clang` on macOS, `msvc`/`clang-cl` on Windows) and skips illegal combinations with a recorded reason rather than failing. **`flags`** applies to GCC/Clang, **`flags_msvc`** to MSVC — separate keys because the flag vocabularies do not overlap and a single list would be a portability trap. **`runtime_link`** (`static`‖`shared`) matters most on Windows, where a mismatched CRT across a plugin boundary is a classic crash source; the cppux ABI contract requires `shared` for plugins, and the generator enforces it.

**`abi_check: true`** compiles a small conformance probe against the cppux headers and verifies symbol visibility, vtable layout, and calling convention before emitting the plugin. It costs a few seconds and eliminates the entire class of "loads but corrupts memory" defects.

### 15.5 Samples

**A. cppux plugin combining ABI parameters and a file catalog.**

```yaml
components:
  - id: kiosk-ui
    kind: cppux-plugin
    language: c++20
    abi: cppux/v2
    service: kiosk-shell
    sources:
      - as: theme
        kind: abi
        connection: shell-abi
        symbol: cppux_param_theme
        signature: "int32_t (*)(void)"
        marshal: direct
      - as: content
        kind: table
        ref: containers.main.tables.content
      - as: icons
        kind: file
        source: icon-catalog
        format: json
        schema: schemas/icons.json
    joins:
      - { left: content, right: icons, on: icon_id, how: left }
    transform:
      - { op: select, fields: [id, title, icon_name, svg_path] }
      - { op: derive, name: contrast, expr: "theme == 1 ? 'dark' : 'light'", type: string }
    output:
      emit: [cpp, hpp, cppux-plugin]
      namespace: "gk::kiosk"
      schema:
        - { name: id, type: string }
        - { name: title, type: string }
        - { name: svg_path, type: string }
        - { name: contrast, type: string }
    plugin:
      enabled: true
      entry: gk_kiosk_plugin_entry
      category: shell
      version_script: abi/cppux.map
      symbol_visibility: hidden
    build:
      compilers: [g++, clang, msvc]
      platforms: [linux, windows, macos]
      standard: c++20
      runtime_link: shared
      abi_check: true
      flags: ["-Wall", "-Wextra"]
      flags_msvc: ["/W4", "/permissive-"]
    seal: { enabled: true, suite: cnsa2, recipients: [bundle] }
```

**B. Hybrid SQL + ABI + file component with a full pipeline.**

```yaml
components:
  - id: reporting-core
    kind: data-component
    service: reporting
    sources:
      - as: local
        kind: sql
        connection: mapdb-main
        query: "SELECT host, ts, value FROM telemetry WHERE ts > :since"
        params: { since: "${var.window_start}" }
        row_type: { host: string, ts: datetime, value: float }
      - as: remote
        kind: sql
        connection: warehouse-sql
        query: "SELECT host, region FROM hosts WHERE active = :active"
        params: { active: true }
      - as: policy
        kind: abi
        connection: shell-abi
        symbol: cppux_param_report_policy
        signature: "const ReportPolicy* (*)(void)"
      - as: overrides
        kind: file
        source: report-overrides
        format: csv
        csv: { delimiter: ",", header: true }
    joins:
      - { left: local, right: remote, on: host, how: left }
      - { left: local, right: overrides, on: host, how: left }
    transform:
      - { op: derive, name: value_adj, expr: "coalesce(override_value, value)", type: float }
      - { op: aggregate, by: [region, host], fn: avg, window: 1h }
      - { op: filter, expr: "policy.include_region(region)" }
      - { op: round, fields: [value_adj], digits: 2 }
      - { op: sort, by: [region, host] }
    output:
      emit: [cpp, hpp, tables]
      namespace: "gk::reporting"
      tables: [containers.main.tables.hourly_summary]
      schema:
        - { name: region, type: string }
        - { name: host, type: string }
        - { name: value_adj, type: float }
    build: { compilers: [g++, clang], platforms: [linux], standard: c++20, optimize: 2 }
    tests: { golden: tests/reporting-golden.json }
```

---

## 16. `containers` and tables — the GenContainer facade

A container is a unified database facade over MapDB, Universal DB, Entity Editor, and WebTableSystem. Tables declared here are the persistence and publishing substrate: datapoints land in them, components emit to them, and CXScript handlers are stored in them.

```yaml
containers:
  main:
    kind: gencontainer
    doc: "Primary facade for the workstation image."
    backends:
      mapdb:  { connection: mapdb-main, primary: true }
      udb:    { connection: udb-main }
      entity_editor: { schema: entities/*.yaml, version: "3.1" }
      webtable: { namespace: "gk.${meta.id}", connection: internal-api }
    facade:
      unified_queries: true
      transactions: { mode: mvcc, isolation: snapshot }
      cache: { enabled: true, ttl: 5s, max_entries: 10000 }
      routing: pushdown-first
    codegen:
      generator: gc_codegen.py
      emit: [cpp, tables, cx]
      namespace: "gk::data"
    tables:
      telemetry:
        doc: "Raw and downsampled hardware samples."
        materialization: table
        backend: mapdb
        schema:
          - { name: ts,       type: datetime, nullable: false }
          - { name: host,     type: string,   nullable: false }
          - { name: sensor,   type: string,   nullable: false }
          - { name: value,    type: float,    unit: degC }
          - { name: quality,  type: enum, states: [good, stale, error], default: good }
        primary_key: [host, sensor, ts]
        indexes:
          - { name: by_time, fields: [ts], type: btree }
          - { name: by_sensor, fields: [sensor, ts], type: btree }
        partition: { by: ts, granularity: 1d }
        retention: 30d
        compression: lz4
        hydrate_from: [datapoints.gpu_temp, datapoints.pkg_temp]
        permissions:
          read:  [telemetry, reporting, publish-gw]
          write: [telemetry]
          admin: [admin-api]
        audit: { writes: true, reads: false }
      hourly_summary:
        materialization: view
        backend: udb
        query: |
          SELECT host, date_trunc('hour', ts) AS hour, avg(value) AS avg_value
          FROM telemetry GROUP BY host, hour
        refresh: { mode: scheduled, schedule: "5 * * * *", incremental: true }
        cache: { ttl: 5m }
        permissions: { read: [reporting, publish-gw], write: [] }
      content:
        materialization: table
        backend: mapdb
        schema:
          - { name: id, type: string }
          - { name: title, type: string }
          - { name: icon_id, type: string }
          - { name: body, type: text }
          - { name: version, type: int }
        primary_key: [id]
        entity_editor: { entity: content_item, editable: true }
        webtable: { exposed: true, page_size: 50, sortable: [title, version] }
        permissions: { read: [kiosk-shell, publish-gw], write: [admin-api] }
```

**`backends`** declares which stores the facade spans and which is `primary` (the default write target and the one used for tables that do not name a backend). **`entity_editor.schema`** points at entity definitions, enabling typed editing UIs; **`webtable.namespace`** scopes the WebTableSystem exposure.

**`facade.unified_queries`** allows a single query to span backends; **`routing`** (`pushdown-first`‖`facade-first`‖`primary-only`) decides where work executes. `pushdown-first` is the performant default; `primary-only` is the conservative choice when you want to guarantee no cross-backend join ever leaves the machine. **`transactions`** sets mode and isolation; cross-backend transactions are **not** supported and attempting one is a generation error rather than a silent partial commit — this is an important limitation to design around.

**`tables[].materialization`** is `table`‖`view`‖`cached`‖`external`. A `view` is computed on read (with optional caching); `cached` is periodically materialized per `refresh`; `external` maps an existing store object without owning it. **`schema`** is the typed column list; types come from Part I §4.2 plus `datetime`, `text`, and `uuid`. **`primary_key`**, **`indexes`**, **`partition`**, **`retention`**, and **`compression`** are storage policy. Partitioning by time at day granularity is the right default for telemetry and makes retention enforcement a partition drop rather than a scan.

**`hydrate_from`** binds datapoints into the table; the generator emits the writer, including the quality column and the staleness semantics from §14.4. **`permissions`** is the authorization matrix with service principals; it is enforced by the facade at runtime *and* checked statically at `compose`, so a component that writes to a table it lacks write permission on fails before it ships. **`audit`** enables write/read auditing into the audit table.

**`entity_editor`** and **`webtable`** per-table blocks connect the facade to the editing and web presentation layers; `webtable.exposed: true` is what makes a table reachable from the publishing container in Part IV, and it is deliberately separate from `permissions` so that "reachable from the web tier" and "readable by the gateway service" are two independent decisions.

---

## 17. Error catalog (Part III stages)

| Code | Stage | Meaning | First action |
|---|---|---|---|
| `GK-SVC-001` | resolve | Duplicate service `id` | Merge by id; remove the duplicate |
| `GK-SVC-002` | resolve | Service references a disabled lane | Enable the lane or change `runtime` |
| `GK-SVC-003` | resolve | Ordering cycle | Read the printed cycle; break with `wants` |
| `GK-SVC-004` | compose | Served connection has `role: client` | Set the connection's role to `server` |
| `GK-SVC-005` | compose | Sandbox denies a declared capability | Add a `sandbox_detail` exception, deliberately |
| `GK-SVC-006` | resolve | Unknown `jit_class` | Define it in `jit.sched_ext.classes` |
| `GK-CONN-001` | resolve | Unknown transport `kind` | Check the catalog in §13.2 |
| `GK-CONN-002` | resolve | Empty `grant` on a used connection | Add the consuming service |
| `GK-CONN-003` | resolve | Inline credentials in `uri` | Move to `auth.secret` |
| `GK-CONN-004` | resolve | `tls.verify: none` under `sec/*` | Use `strict` with a declared CA |
| `GK-CONN-005` | resolve | Unauthenticated `vsock`/abstract socket | Add `auth` |
| `GK-CONN-006` | resolve | ABI `thread_model` mismatch | Align connection and plugin |
| `GK-CONN-007` | resolve | eBPF map shape disagrees with program | Align `maps` with `jit` |
| `GK-DP-001` | resolve | `kind`/`type` incompatible | See the compatibility table |
| `GK-DP-002` | resolve | Bind keys illegal for the connection kind | See the bind table in §14.5 |
| `GK-DP-003` | resolve | Unit mismatch on binding | Fix the source path or the unit |
| `GK-DP-004` | resolve | Multiple producers for an `out` point | Name one `producer` |
| `GK-DP-005` | resolve | Direction violation in expose/consume | Correct `direction` or the wiring |
| `GK-DP-006` | codegen | Pipeline step schema mismatch | Read the step index and both schemas |
| `GK-COMP-001` | codegen | ABI signature mismatch vs cppux headers | Correct `signature` |
| `GK-COMP-002` | codegen | Illegal compiler/platform combination | Remove it; the reason is printed |
| `GK-COMP-003` | codegen | Plugin `runtime_link: static` | Use `shared` per the cppux ABI |
| `GK-COMP-004` | codegen | Join key type mismatch | Cast explicitly in the pipeline |
| `GK-CONT-001` | codegen | Cross-backend transaction requested | Redesign to single-backend writes |
| `GK-CONT-002` | compose | Component lacks table write permission | Grant it or change the writer |
| `GK-TBL-001` | codegen | Table schema drift vs component output | Pin `output.schema` explicitly |

---

# gen_kernel — Production Manual

## Part IV — Security, Policy, Publishing, and Handoff

**Schema:** `genkernel/v1` · **Stages covered:** `seal`, the kernel-side `jit` payload build, `publish`, `bundle`, `image`

*Continues from Parts I–III. This part covers the trust boundary: how artifacts are sealed and signed, how in-kernel policy is safely tailorable, how the system publishes itself, and the exact contract by which the bundle leaves the factory.*

---

## 18. `cipher` — suites, seeding, custody, and sealing

`cipher` configures `genetic_cipher` and drives `gcgen` during the `seal` stage. It has three responsibilities that are easy to conflate and must be kept separate: **algorithm policy** (what is permitted), **key custody** (who holds the material), and **sealing** (what gets encrypted, bound to what, and decryptable by whom).

### 18.1 Suite selection

```yaml
cipher:
  enabled: true
  provider: genetic_cipher
  version_min: "3.0"
  suite: cnsa2
  hybrid: true
  policy:
    min_rsa_bits: 3072
    min_ecc_curve: P-384
    min_hash: sha384
    pqc_required_when: "label.sec.cnsa2"
    exceptions:
      - id: kernel-module-signature
        reason: "Kernel module signing supports RSA/ECDSA only."
        algorithms: [ecdsa-p384, rsa-4096]
        scope: modules.signing
      - id: upstream-pgp
        reason: "Upstream kernel tarballs are signed with maintainer RSA keys."
        scope: sources.verify
```

**`suite`** is `cnsa1`‖`cnsa2`‖`custom` and is the single most consequential option in this section. It is not a label you apply for appearances; it selects a closed algorithm set and turns every weaker choice elsewhere in the document into a policy denial (exit 13).

| Primitive | `cnsa1` | `cnsa2` |
|---|---|---|
| Symmetric | AES-256 (GCM or CBC+HMAC) | AES-256-GCM |
| Hash | SHA-384 or SHA-512 | SHA-384 or SHA-512 |
| Key agreement | ECDH P-384 | ML-KEM-1024 (hybrid with ECDH P-384 when `hybrid: true`) |
| Signatures | ECDSA P-384, RSA ≥ 3072 | ML-DSA-87 |
| KDF | HKDF-SHA-384 | HKDF-SHA-384 |
| Firmware/software signing | ECDSA P-384 / RSA-3072 | ML-DSA-87 (LMS/XMSS accepted for boot ROM paths) |

**`hybrid: true`** (the default under `cnsa2`) constructs composite key agreement — ML-KEM-1024 *combined with* ECDH P-384, with both shared secrets fed into the KDF. This is the conservative posture during the PQC transition: the construction is at least as strong as the classical component if the post-quantum scheme is later weakened, and at least as strong as the PQ component if the classical one falls to a cryptanalytic quantum attack. Setting it `false` yields pure ML-KEM and is legal, but the manifest records the choice prominently because it changes the security argument.

**`policy.exceptions`** is the mechanism that keeps this honest rather than aspirational. Two limitations are real and unavoidable: the Linux kernel's module signature verification does not implement ML-DSA, and upstream maintainers sign tarballs with the RSA keys they have. Rather than either failing every CNSA 2.0 build or silently ignoring the requirement, you declare a *scoped* exception with a reason. Exceptions are copied verbatim into `provenance.json` and surfaced in the bundle manifest's `security.exceptions` list, so an auditor sees exactly where classical algorithms remain and why. An exception without `reason` and `scope` is rejected; an exception whose `scope` is broader than a known limitation is rejected. `policies` may forbid exceptions entirely for a given channel, in which case the build fails with the specific limitation named — which is the correct outcome if your requirement genuinely cannot tolerate it.

**`custom`** requires a `suites` block defining each primitive explicitly, and is refused under any `sec/*` label unless `policies.allow_custom_suites` is set. It exists for interoperability with legacy systems, not for choosing something you like better.

### 18.2 PRNG and seeding

```yaml
cipher:
  prng:
    engine: genetic_prng
    seed_bits: 512
    seed_sources:
      - { kind: getrandom, weight: 1 }
      - { kind: rdseed, weight: 1, optional: true }
      - { kind: jitter, bits: 256, samples: 64 }
      - { kind: pkcs11, token: "gk-prod", bytes: 64 }
      - { kind: file, path: /var/lib/gk/seed.bin, bytes: 64, refresh: true }
    combine: hkdf-sha384
    min_entropy_bits: 384
    drbg: hmac-sha512
    reseed_interval: 1h
    reseed_bytes: 4GiB
    fork_safety: reseed
    deterministic: { enabled: false }
```

**`seed_bits`** is the option that replaces the historical 64-bit ceiling. It accepts 128–4096 and defaults to 512 under `cnsa2`. Seed material of the declared width is collected, combined, and passed to the generator **without truncation**; the legacy scalar `seed: <integer>` form is still parsed but is deprecated (`GK-CIPHER-010`), coerced into a `seed_bits: 64` configuration, and refused outright under `cnsa2`. If you are migrating an older document, the fix is to delete the scalar seed and let entropy sourcing do its job — a fixed seed has no place in a production sealing path.

**`seed_sources`** is an ordered list of contributors. `getrandom` is the kernel CSPRNG and SHOULD always be present with non-zero weight; it is the only source with a defensible entropy claim on a modern Linux system. `rdrand`/`rdseed` are CPU instructions, marked `optional: true` because they are absent on some parts and have a documented failure history — they are supplements, never the sole source. `jitter` collects timing entropy and is a fallback for early-boot or embedded environments with no hardware RNG; its `bits` estimate is conservative and the orchestrator refuses to count it toward `min_entropy_bits` beyond a documented ceiling. `pkcs11` pulls from a token's DRBG. `file` reads a persisted seed (the classic distro seed-file pattern); `refresh: true` rewrites it after use so the next boot does not reuse the same material.

**`combine`** is `xor`‖`hkdf-sha384`‖`hkdf-sha512`. Use HKDF. XOR-combining is only as good as the strongest source *if* sources are independent, which is an assumption you cannot verify; HKDF extracts uniformly from the concatenation regardless. **`min_entropy_bits`** is a floor on the estimated total; failing it aborts `seal` rather than producing weakly-sealed components — a failure here on an embedded board is a genuine finding, and the remediation is to add a hardware RNG or provision a seed file at manufacture, not to lower the floor.

**`drbg`** selects the deterministic expansion construction (`hmac-sha512`‖`ctr-aes256`), **`reseed_interval`** and **`reseed_bytes`** bound how much output is produced before reseeding, and **`fork_safety: reseed`** guarantees a forked child never shares parent state — essential when a generated component forks workers. **`deterministic.enabled`** produces a reproducible stream from a fixed seed for test vectors only; it is refused whenever `artifacts.sign` is true, which structurally prevents a test-mode generator from producing production artifacts.

### 18.3 Key custody and rotation

```yaml
cipher:
  keys:
    custody: pkcs11
    pkcs11:
      module: /usr/lib/softhsm/libsofthsm2.so
      token: "gk-prod"
      pin_source: agent
    handles:
      bundle_signing: "pkcs11:token=gk-prod;object=bundle-sign;type=private"
      component_seal: "pkcs11:token=gk-prod;object=comp-seal;type=private"
      module_signing: "pkcs11:token=gk-prod;object=mod-sign;type=private"
    threshold: { enabled: true, shares: 5, quorum: 3, holders: [ops, security, release] }
    rotation:
      interval: 365d
      overlap: 30d
      on_compromise: immediate
      re_seal_on_rotate: true
    escrow: { enabled: true, method: wrapped, wrap_key: "pkcs11:...;object=escrow" }
    audit: { log_operations: true, log_path: work/out/reports/key-audit.jsonl }
```

**`custody`** is `pkcs11`‖`file`‖`agent`‖`threshold`. `pkcs11` is the production recommendation: private material never enters the orchestrator's address space, operations are performed on-token, and the audit log records every use. `file` is acceptable for development and for airgapped signing stations with encrypted volumes; it is refused under `sec/cnsa2` unless the file root is on a declared encrypted mount. `agent` delegates to a signing agent (ssh-agent-style or a remote signing service) and is the right choice when policy forbids keys on build hosts at all.

**`handles`** maps logical roles to provider URIs. The three roles are distinct keys and MUST NOT be collapsed into one: `bundle_signing` (ML-DSA-87 under CNSA 2.0), `component_seal` (ML-KEM-1024 recipient key), and `module_signing` (ECDSA P-384, per the exception in §18.1). Using one key for all three is a policy denial, because a compromise of the module-signing key — which lives on every target machine's keyring — must not compromise bundle signing.

**`threshold`** splits custody so that `quorum` of `shares` holders must authorize a signing operation. It applies to `bundle_signing` only; component sealing is per-build and cannot require human quorum without making CI impossible. **`rotation`** schedules key replacement; `overlap` keeps the previous key valid for verification during the window so machines built before rotation still verify. **`re_seal_on_rotate: true`** re-runs `seal` for cached components under the new recipient key, which costs build time but avoids a fleet with mixed recipient keys. **`on_compromise: immediate`** is the documented behavior when a key is revoked: rotation is forced, the old key is added to the revocation list published in the manifest, and `gen_desktop` refuses bundles signed by revoked keys.

**`escrow`** wraps a copy of component-sealing material under a separate escrow key so sealed components remain recoverable if the primary token is lost. Disable it only if you genuinely want data loss on token failure — for a sealed OS component that usually means an unbootable machine with no recovery path.

### 18.4 Sealing

```yaml
cipher:
  sealing:
    enabled: true
    format: gc/1
    aead: aes256-gcm
    kdf: hkdf-sha384
    kem: ml-kem-1024
    signature: ml-dsa-87
    chunk_size: 1MiB
    compress: { format: zstd, level: 19, before: encrypt }
    recipients: [bundle, host, operator]
    bind: [meta.id, meta.version, manifest_digest, suite]
    header_cleartext: [id, version, suite, format]
    targets:
      - components/*
      - runtime/personalities/*
    exclude: ["runtime/lanes/jvm/**"]
    verify_on_seal: true
```

**`recipients`** determines who can decrypt. `bundle` binds to the bundle's own identity key (the component decrypts only inside the correct bundle on a machine that has unlocked it); `host` binds to a per-machine key derived at install time from a hardware-rooted secret; `operator` adds an administrative recovery recipient. Adding `operator` is a deliberate availability-versus-confidentiality trade and is recorded in the manifest — a component sealed only to `host` cannot be recovered if the machine's TPM is cleared.

**`bind`** is the anti-replay binding. Every listed value is mixed into the key derivation and authenticated in the header, so a component sealed for `wk-main` version `6.12.8-gk1` cannot be decrypted inside a different product, a different version, or a bundle whose manifest digest differs. `manifest_digest` is late-bound and is the strongest of these: it ties the component to the *exact* bundle contents. Note the ordering consequence — sealing must therefore run after the manifest is computed but before the bundle is signed, which is why `seal` sits where it does in the stage graph and why `artifacts.sign` covers the sealed components rather than the reverse.

**`chunk_size`** bounds the AEAD chunk. Smaller chunks mean more per-chunk overhead but allow streaming decryption with bounded memory, which matters for a large JVM payload on a memory-constrained edge node. 1 MiB is the tested default. **`compress.before: encrypt`** compresses first (correct — ciphertext does not compress); be aware that compression before encryption leaks length information about the plaintext, which is acceptable for software payloads and unacceptable for secret-bearing data. The orchestrator warns when a component whose sources include `ref<secret>` values is compressed.

**`header_cleartext`** lists fields left unencrypted so a loader can identify and route a component without decrypting it. Only the four listed fields are permitted; anything else is a policy denial, because an unauthenticated cleartext header field is a tampering surface. **`targets`/`exclude`** select what is sealed. The common production pattern — reflected in Part II §10.1 — is to seal application components and personalities while leaving a large, digest-verified runtime lane unsealed, recording that decision explicitly rather than letting it be an accident of globbing.

**`verify_on_seal: true`** performs a decrypt-and-compare round trip immediately after sealing. It costs a few seconds per component and catches custody misconfiguration at build time instead of at first boot on a customer machine. Leave it on.

### 18.5 Samples

**A. CNSA 2.0 production posture with token custody.**

```yaml
cipher:
  enabled: true
  suite: cnsa2
  hybrid: true
  prng:
    seed_bits: 512
    seed_sources:
      - { kind: getrandom, weight: 2 }
      - { kind: rdseed, weight: 1, optional: true }
      - { kind: pkcs11, token: "gk-prod", bytes: 64 }
    combine: hkdf-sha384
    min_entropy_bits: 384
    drbg: hmac-sha512
    reseed_interval: 1h
    fork_safety: reseed
  keys:
    custody: pkcs11
    handles:
      bundle_signing: "pkcs11:token=gk-prod;object=bundle-sign;type=private"
      component_seal: "pkcs11:token=gk-prod;object=comp-seal;type=private"
      module_signing: "pkcs11:token=gk-prod;object=mod-sign;type=private"
    threshold: { enabled: true, shares: 5, quorum: 3 }
    rotation: { interval: 365d, overlap: 30d, re_seal_on_rotate: true }
  sealing:
    enabled: true
    recipients: [bundle, host, operator]
    bind: [meta.id, meta.version, manifest_digest]
    targets: ["components/*", "runtime/personalities/*"]
    exclude: ["runtime/lanes/jvm/**"]
    verify_on_seal: true
  policy:
    exceptions:
      - { id: kernel-module-signature, scope: modules.signing, algorithms: [ecdsa-p384], reason: "Kernel supports ECDSA/RSA module signatures only." }
      - { id: upstream-pgp, scope: sources.verify, reason: "Upstream maintainer keys are RSA." }
```

**B. Development posture — file custody, no sealing, fast iteration.**

```yaml
profiles:
  dev:
    match: "ops/debug && !ops/ci"
    overlay:
      cipher:
        enabled: true
        suite: cnsa1
        sealing: { enabled: false }
        keys: { custody: file, pkcs11: null, threshold: { enabled: false } }
        prng: { seed_bits: 256, seed_sources: [{ kind: getrandom, weight: 1 }], min_entropy_bits: 256 }
      artifacts: { sign: false, attest: false }
```

**C. Airgapped signing station with escrow and no network timestamping.**

```yaml
cipher:
  suite: cnsa2
  keys:
    custody: file
    file: { root: /mnt/encrypted/keys, mode: "0600", require_encrypted_mount: true }
    escrow: { enabled: true, method: wrapped, wrap_key: "file:escrow-wrap.pem" }
    audit: { log_operations: true }
  sealing: { recipients: [bundle, operator], bind: [meta.id, manifest_digest] }
artifacts:
  signing: { timestamp: null }
```

---

## 19. `jit` — the System JIT policy layer

The System JIT is the in-kernel tailoring layer: eBPF programs and a sched_ext scheduler that adapt the running kernel to observed workload, driven by userspace policy running in a managed lane. It is the most powerful section in the schema and consequently the most heavily guarded.

### 19.1 Structure

```yaml
jit:
  enabled: true
  service: system-jit
  personality: policy-llvm
  pin_root: /sys/fs/bpf/gk
  require_kconfig: [CONFIG_BPF_SYSCALL, CONFIG_DEBUG_INFO_BTF, CONFIG_SCHED_CLASS_EXT]

  ebpf:
    programs:
      - id: sched-main
        kind: sched_ext
        source: scx_lavd
        version: "1.2.0"
        mode: gaming
        signed: true
      - id: io-trace
        kind: tracing
        source: probes/io-latency.bpf.o
        attach: { type: tracepoint, point: "block:block_rq_issue" }
        signed: true
    verifier: { log_level: 1, strict: true, max_instructions: 1000000 }
    load_order: [io-trace, sched-main]
    pin: true

  sched_ext:
    program: sched-main
    mode: "${if(label.use.gaming, 'gaming', 'default')}"
    classes:
      interactive: { priority: high, slice: 2ms, preempt: true, weight: 400 }
      batch:       { priority: low,  slice: 20ms, preempt: false, weight: 50 }
      latency-crit:{ priority: high, slice: 1ms, preempt: true, weight: 800, max_cpu_share: "25%" }
    fallback: { on_error: cfs, on_stall: cfs, watchdog: 5s, abort_timeout: 30s }

  policy:
    inputs:  [datapoints.load_avg, datapoints.sched_latency_ns, datapoints.gpu_temp]
    outputs: [connections.ebpf-maps]
    loop: { interval: 100ms, hysteresis: 3, deadband: 0.05 }
    guards:
      max_cpu_share: "80%"
      min_idle: "10%"
      latency_budget: 5ms
      deny_programs: [scx_flatcg]
      max_dispatch_depth: 8
    dry_run: false

  safety:
    require_signed_programs: true
    keyring: keys/bpf-signers.pgp
    abort_on_verifier_fail: true
    disable_on_panic: true
    audit: work/out/reports/jit-audit.jsonl
```

### 19.2 Programs and attachment

**`ebpf.programs[].kind`** is `sched_ext`‖`tracing`‖`kprobe`‖`tracepoint`‖`fentry`‖`fexit`‖`lsm`‖`cgroup`‖`xdp`‖`sockops`. The kind determines legal `attach` forms and required kernel support. **`source`** is either a named upstream scheduler (`scx_lavd`, `scx_rusty`, `scx_bpfland`, `scx_flatcg`) resolved from a pinned `sources` entry, or a path to a compiled `.bpf.o`. Object files MUST be built with BTF and CO-RE relocations; the orchestrator checks for `.BTF` and `.BTF.ext` sections and refuses an object without them, because a non-CO-RE object will fail relocation on a different kernel build in ways that are painful to diagnose.

**`attach`** specifies `type` and `point` for probe programs; for `sched_ext` the attachment is implicit (the scheduler registers as a scheduling class) and specifying `attach` is an error. **`signed: true`** requires a detached signature verifiable against `safety.keyring`; under any `sec/*` label, unsigned programs are refused. **`load_order`** matters because tracing programs that populate maps should be attached before the scheduler that reads them — the orchestrator warns when a map consumer precedes its producer in the order.

**`verifier.log_level`** controls kernel verifier verbosity (0–2); level 1 is the right default because a verifier rejection without a log is nearly undebuggable. **`strict: true`** treats any verifier warning as fatal. **`pin: true`** pins programs and maps under `pin_root` so they survive the loading process exiting — required for sched_ext, since the scheduler must remain attached after the policy service's loader phase completes.

### 19.3 Scheduling classes

**`sched_ext.classes`** is the named vocabulary that services reference via `scheduling.jit_class` (Part III §12.9). Each class declares `priority`, `slice` (duration), `preempt`, `weight`, optional `cpu_affinity` (cpuset), and optional `max_cpu_share`.

The class abstraction exists so that services declare *intent* (`interactive`) rather than scheduler parameters, and the mapping from intent to parameters lives in one place per profile. A gaming profile maps `interactive` to a 2 ms slice with aggressive preemption; a throughput profile maps the same class name to a 20 ms slice with batching. Services do not change; the policy does. This is the mechanism that makes one document family serve latency-sensitive desktops and batch servers without service-level edits.

**`max_cpu_share`** on a class is a hard guard: the scheduler will not let that class exceed the share even under contention, which prevents a runaway interactive service from starving everything else. **`mode`** passes a named operating mode to the scheduler program itself (`gaming`, `powersave`, `default`, `server`); legal values are program-specific and validated against the program's declared mode list.

### 19.4 The policy loop

**`policy.inputs`** are the datapoints the userspace policy reads; **`outputs`** are the connections it writes (typically `ebpf-map`). **`loop.interval`** is the control period; **`hysteresis`** requires N consecutive observations before a policy change; **`deadband`** suppresses changes below a relative threshold. Together these three prevent oscillation, which is the characteristic failure mode of a feedback-controlled scheduler: without them, the system alternates between two configurations at the control frequency and performs worse than either.

The loop runs in the personality declared by `personality` — typically the LLVM lane, because policy evaluation needs to be fast and predictable. Part III §12 established that this service is sandboxed strictly and reaches the kernel only through the declared `ebpf-map` connection; it has no other kernel write primitive.

**`guards`** are hard limits enforced *in the kernel program*, not in userspace, so a buggy or compromised policy service cannot exceed them. `max_cpu_share` and `min_idle` bound aggregate behavior; `latency_budget` triggers fallback if dispatch latency exceeds it; `deny_programs` is an allowlist complement that refuses named schedulers regardless of what the document says elsewhere; `max_dispatch_depth` bounds scheduling recursion. Guards are compiled into the program at build time and their values appear in the manifest, so the enforced posture is auditable without reading BPF bytecode.

**`dry_run: true`** loads tracing programs and runs the policy loop but does **not** attach the scheduler; map writes go to a shadow map. This is the correct way to validate a new policy on a production-like workload, and it should be a mandatory CI stage before any policy change ships.

### 19.5 Fallback and safety

**`sched_ext.fallback`** is the most important safety configuration in the section. `on_error: cfs` means any scheduler error returns the system to the default CFS/EEVDF scheduler rather than panicking; `on_stall: cfs` handles the case where the scheduler stops dispatching; `watchdog` is the stall detection window; `abort_timeout` bounds how long the kernel waits for the userspace scheduler before forcibly aborting it. The kernel's sched_ext framework provides this abort mechanism natively; these options configure it and assert that it is enabled.

**`safety.abort_on_verifier_fail: true`** refuses to continue the build if a program fails verification against the target kernel's BTF at build time (the factory runs a verification pass in a sandboxed loader). **`disable_on_panic: true`** ensures the JIT layer is not re-attached after a panic-triggered reboot until an operator clears a flag, which prevents a panic loop caused by a bad policy. **`require_signed_programs`** and **`keyring`** enforce provenance on BPF objects with the same rigor as kernel modules — BPF runs in kernel context and deserves the same supply-chain treatment.

### 19.6 Samples

**A. Gaming desktop, latency-biased.**

```yaml
jit:
  enabled: true
  service: system-jit
  personality: policy-llvm
  ebpf:
    programs:
      - { id: sched-main, kind: sched_ext, source: scx_lavd, version: "1.2.0", mode: gaming, signed: true }
      - { id: io-trace, kind: tracing, source: probes/io-latency.bpf.o, attach: { type: tracepoint, point: "block:block_rq_issue" }, signed: true }
    load_order: [io-trace, sched-main]
    pin: true
  sched_ext:
    program: sched-main
    mode: gaming
    classes:
      interactive: { priority: high, slice: 1ms, preempt: true, weight: 800 }
      batch: { priority: low, slice: 20ms, preempt: false, weight: 50 }
    fallback: { on_error: cfs, on_stall: cfs, watchdog: 3s, abort_timeout: 15s }
  policy:
    inputs: [datapoints.load_avg, datapoints.sched_latency_ns]
    outputs: [connections.ebpf-maps]
    loop: { interval: 50ms, hysteresis: 3, deadband: 0.05 }
    guards: { max_cpu_share: "85%", min_idle: "5%", latency_budget: 3ms }
  safety: { require_signed_programs: true, keyring: keys/bpf-signers.pgp, abort_on_verifier_fail: true }
```

**B. Power-conscious laptop.**

```yaml
jit:
  enabled: true
  sched_ext:
    program: sched-main
    mode: powersave
    classes:
      interactive: { priority: high, slice: 4ms, preempt: true, weight: 200 }
      background:  { priority: low, slice: 40ms, preempt: false, weight: 10, max_cpu_share: "20%" }
    fallback: { on_error: cfs, on_stall: cfs, watchdog: 8s }
  ebpf:
    programs: [{ id: sched-main, kind: sched_ext, source: scx_bpfland, version: "1.1.0", mode: powersave, signed: true }]
  policy:
    inputs: [datapoints.battery_pct, datapoints.pkg_temp, datapoints.load_avg]
    loop: { interval: 250ms, hysteresis: 4 }
    guards: { max_cpu_share: "70%", latency_budget: 20ms }
```

**C. Policy validation lane (CI, never shipped).**

```yaml
profiles:
  jit-validation:
    match: "ops/ci && use/build"
    overlay:
      jit:
        dry_run: true
        sched_ext: { fallback: { watchdog: 2s, abort_timeout: 5s } }
        policy: { loop: { interval: 20ms } }
        safety: { abort_on_verifier_fail: true, disable_on_panic: false }
      artifacts: { sign: false, retention: 7d }
```

---

## 20. `publish` — the gen_webserver hybrid container

`publish` produces the definition for the `gen_webserver` hybrid publishing container. "Hybrid" means static assets, table-driven pages, and dynamic CXScript handlers coexist in one container, with **handler bodies stored in GenContainer tables** rather than baked into the image — so content and behavior can be updated without rebuilding the kernel bundle.

### 20.1 Structure

```yaml
publish:
  enabled: true
  container: gen_webserver
  mode: hybrid
  service: publish-gw
  abi: cppux/v2

  listeners:
    internal:
      bind: "0.0.0.0:8443"
      connection: publish-https
      tls: { min_version: "1.3", verify: strict, cert: certs/gw.pem, key: "${param.gw_key_secret}", client_ca: certs/internal-ca.pem, mtls: true }
      auth: { mode: mtls, allow_groups: [gk-admin] }
      rate_limit: { rps: 200, burst: 400 }
      max_body: 4MiB
      timeouts: { header: 5s, read: 15s, write: 30s, idle: 120s }

  routes:
    - { path: "/", kind: table, table: containers.main.tables.content, render: webtable, index: true }
    - { path: "/api/telemetry", kind: cx, handler: telemetry_latest, methods: [GET] }
    - { path: "/api/config", kind: cx, handler: config_write, methods: [POST], auth: required }
    - { path: "/static", kind: static, root: assets/, cache: 1h, immutable: true }
    - { path: "/health", kind: builtin, handler: health }

  cxscript:
    storage: table
    table: containers.main.tables.cx_handlers
    language: cx/1
    compile: jit
    backend: llvm
    sandbox: strict
    handlers:
      - id: telemetry_latest
        source: cx/telemetry_latest.cx
        methods: [GET]
        inputs: [datapoints.gpu_temp, datapoints.pkg_temp]
        tables: [containers.main.tables.telemetry]
        cache: { ttl: 2s, key: "query.host" }
        timeout: 2s
      - id: config_write
        source: cx/config_write.cx
        methods: [POST]
        outputs: [datapoints.display_brightness]
        auth: { required: true, groups: [gk-admin] }
        audit: true
        rate_limit: { rps: 2 }

  webtable:
    theme: material
    icons: builtin
    page_size: 50
    sortable: true

  security:
    csp: "default-src 'self'; script-src 'self'"
    cors: { allow_origins: [], allow_credentials: false }
    csrf: { enabled: true, token_header: X-GK-CSRF }
    headers: { X-Content-Type-Options: nosniff, Referrer-Policy: no-referrer }

  observability:
    access_log: { target: journal, structured: true }
    metrics: true
    trace: false
```

### 20.2 Listeners

**`listeners`** is a map of named listeners; `publish.listeners: [internal]` in a profile (Part I §5.2) selects which are active. **`bind`** is the address and port. **`connection`** references a `connections` entry that supplies transport-level policy and, critically, the `grant` list — the gateway service must be granted there.

**`tls`** on a listener is server-side TLS: `cert`, `key` (always a secret handle), `min_version`, `client_ca` and `mtls` for client authentication. Under `cnsa2` the certificate's algorithm is checked against the suite policy, with the same scoped-exception mechanism available if a public-facing certificate must remain ECDSA P-256 for client compatibility — though the recommended answer there is a separate public listener with an explicit exception, not a weakened internal one.

**`auth.mode`** is `none`‖`mtls`‖`token`‖`basic`‖`oidc`. `none` on a non-loopback listener is refused under any `sec/*` label and warns loudly otherwise. **`rate_limit`**, **`max_body`**, and **`timeouts`** are the basic resource guards; set them on every listener, because an unbounded body size on an administrative endpoint is a trivial denial-of-service.

A listener bound to a non-loopback address is recorded in the manifest's `security.exposure` list. `gen_desktop` surfaces this in its image summary, so "this image listens on the network" is a visible property of the artifact rather than a discovery made during a penetration test.

### 20.3 Routes

**`routes[].kind`** is `static`‖`table`‖`cx`‖`builtin`‖`proxy`.

`static` serves files from `root` (bundle-relative), with `cache` and `immutable` controlling cache headers. `table` renders a GenContainer table through WebTableSystem; `render` selects the presentation (`webtable`‖`json`‖`csv`‖`entity`), and the table's own `webtable.exposed` flag (Part III §16) must be true — routing to a non-exposed table is `GK-PUB-003`. This two-key interlock is deliberate: exposing a table to the web tier requires both a data-layer decision and a routing decision.

`cx` dispatches to a CXScript handler by id. `builtin` covers health, metrics, and readiness endpoints provided by the container itself. `proxy` forwards to an upstream connection and is refused under `ops/airgap`.

Route matching is longest-prefix with explicit precedence; overlapping routes with equal specificity are an error rather than a silent ordering choice.

### 20.4 CXScript handlers in tables

This is the defining capability of the hybrid container. **`cxscript.storage: table`** means handler source lives in a GenContainer table (`table` names it), so handlers are data: versioned, permissioned, auditable, and updatable at runtime. The alternative `storage: bundle` bakes them into the image for immutable appliances.

The handler table's schema is generated automatically and contains at minimum `id`, `version`, `source`, `signature`, `methods`, `inputs`, `outputs`, `enabled`, and `updated_at`. Handler source is **signed** on write (under `sec/*` labels, unsigned writes are refused), and the gateway verifies the signature before compilation — this is what makes runtime-updatable behavior safe rather than a remote code execution channel.

**`compile`** is `jit`‖`aot`‖`interp`. `jit` compiles on first use and caches; `aot` compiles at `publish` stage and stores native code alongside source (faster cold start, arch-locked); `interp` is the safest and slowest, appropriate for a strictly sandboxed administrative surface. **`backend`** is `llvm`‖`lowl`; `lowl` is experimental and gated exactly as elsewhere in the schema.

**`handlers[].inputs`/`outputs`** declare which datapoints a handler may read or write. These are enforced: a handler attempting to touch an undeclared datapoint is denied at runtime and flagged at `publish` by static analysis of the source. **`tables`** likewise bounds table access, intersected with the gateway service's own table permissions — a handler can never exceed the service's grants. **`cache`**, **`timeout`**, **`rate_limit`**, **`auth`**, and **`audit`** are per-handler policy; `audit: true` on any mutating handler is strongly recommended and is required under `sec/*`.

**`sandbox`** applies the same presets as services (§12.8), with an additional restriction: CX handlers never receive filesystem access beyond declared static roots and never receive network access beyond declared connections.

### 20.5 Samples

**A. Internal-only mTLS gateway with table browsing and a read API.**

```yaml
publish:
  enabled: true
  mode: hybrid
  service: publish-gw
  listeners:
    internal:
      bind: "10.0.0.5:8443"
      connection: publish-https
      tls: { min_version: "1.3", cert: certs/gw.pem, key: "${param.gw_key_secret}", client_ca: certs/internal-ca.pem, mtls: true }
      auth: { mode: mtls, allow_groups: [gk-admin] }
      rate_limit: { rps: 100, burst: 200 }
      max_body: 1MiB
  routes:
    - { path: "/", kind: table, table: containers.main.tables.content, render: webtable, index: true }
    - { path: "/api/telemetry", kind: cx, handler: telemetry_latest, methods: [GET] }
    - { path: "/health", kind: builtin, handler: health }
  cxscript:
    storage: table
    table: containers.main.tables.cx_handlers
    compile: jit
    backend: llvm
    sandbox: strict
    handlers:
      - id: telemetry_latest
        source: cx/telemetry_latest.cx
        methods: [GET]
        inputs: [datapoints.gpu_temp, datapoints.pkg_temp]
        tables: [containers.main.tables.telemetry]
        cache: { ttl: 2s }
        timeout: 2s
  security:
    csp: "default-src 'self'"
    csrf: { enabled: true }
```

**B. Kiosk: static content only, no dynamic surface.**

```yaml
publish:
  enabled: true
  mode: static
  listeners:
    local: { bind: "127.0.0.1:8080", connection: publish-http, auth: { mode: none }, rate_limit: { rps: 50 } }
  routes:
    - { path: "/", kind: static, root: assets/kiosk, cache: 1h, immutable: true }
    - { path: "/content", kind: table, table: containers.main.tables.content, render: json }
  cxscript: { storage: bundle, handlers: [] }
  security: { csp: "default-src 'self'; script-src 'none'", cors: { allow_origins: [] } }
```

**C. Immutable appliance with AOT handlers baked into the bundle.**

```yaml
publish:
  mode: hybrid
  cxscript:
    storage: bundle
    compile: aot
    backend: llvm
    sandbox: strict
    handlers:
      - { id: status, source: cx/status.cx, methods: [GET], inputs: [datapoints.collector_health], timeout: 1s }
      - { id: config_write, source: cx/config_write.cx, methods: [POST], outputs: [datapoints.display_brightness], auth: { required: true, groups: [gk-admin] }, audit: true, rate_limit: { rps: 1 } }
  listeners:
    admin: { bind: "127.0.0.1:9443", connection: publish-https, tls: { cert: certs/admin.pem, key: "${param.gw_key_secret}" }, auth: { mode: token, secret: "${param.admin_token}" } }
```

---

## 21. `image` — the handoff contract to gen_desktop

`gen_kernel` does not build disk images. It produces a bundle and a **handoff descriptor** that `gen_desktop`'s image stage consumes. This section defines that contract precisely; getting it wrong is the most common integration failure between the two projects.

```yaml
image:
  handoff: gen_desktop
  bundle_id: "${meta.id}"
  bundle_path: "work/out/bundle/${meta.id}/${meta.version}/${param.target_arch}/kernel.gkb"
  desktop_definition: ../gen_desktop/desktop.yaml
  desktop_schema: cppux/v2
  abi: cppux/v2
  verify_handoff: true

  boot:
    loader: systemd-boot
    entry_title: "${meta.name} (${var.krel})"
    cmdline: "root=UUID=${param.root_uuid} rw ${var.cmdline_extra}"
    console: "${param.console}"
    timeout: 5s
    default_entry: true
    secure_boot:
      enabled: true
      shim: true
      sbat: "gk,1,Amatarazzo Consulting,gen_kernel,${meta.version}"
      signing_key: "${param.bundle_signing_key}"

  rootfs:
    fs: "${param.storage.root_fs}"
    readonly: false
    overlay: none
    layout: standard
    encrypted: "${param.storage.luks}"

  init:
    system: systemd
    units_from: services
    enable: [hw-collector, telemetry, system-jit, publish-gw]
    mask: [debug-shell]

  firmware: { install: true, subsets_from: sources.firmware }
  dtb: { install: auto }

  emit:
    handoff: work/out/reports/handoff.json
    manifest: true
    plan: true
```

**`handoff`** is `gen_desktop`‖`external`‖`none`. `external` emits the bundle and handoff descriptor without invoking anything, for integration with a third-party image builder; `none` produces the bundle only and is the right choice for a kernel-only CI lane.

**`bundle_id`** and **`bundle_path`** identify the artifact. **`desktop_definition`** points at the cppux desktop YAML (schema v2) that will consume it; the orchestrator reads that document to perform the compatibility checks below rather than trusting the operator. **`desktop_schema`** and **`abi`** declare the expected contract versions.

**`verify_handoff: true`** performs four checks before declaring success, and each corresponds to a real failure mode:

1. **ABI agreement.** `image.abi` = `runtime.bridge.cppux_abi` = the `abi` declared in the desktop definition. A mismatch means plugins will not load.
2. **Service closure.** Every service the desktop definition expects to be present exists in `services/` inside the bundle, and every service it expects absent is absent.
3. **Boot capability.** The declared `rootfs.fs`, encryption, and overlay are supported by the kernel config *and* present in the initramfs. This is the check that catches "root filesystem driver is a module and the initramfs omits it."
4. **Table availability.** Every table the desktop definition references is present in the bundle's `tables/` payload with a compatible schema.

Failure is exit 12 with the specific check named. These checks are why the two projects can evolve independently without producing unbootable combinations.

**`boot`** configures the entry the image stage will write. `loader` is `systemd-boot`‖`grub`‖`uboot`‖`uki`‖`none`; selecting `uki` requires `modules.initramfs.uki.enabled` (Part II §9.4) and changes the entry to reference the unified image rather than separate kernel/initrd. **`cmdline`** is composed from typed params — note that `param.console` is a `oneof` (Part I §4.8) and is rendered by the orchestrator into the correct `console=` syntax, which is why you should not hand-write console arguments. **`secure_boot`** declares shim/SBAT metadata and the signing key; the actual signing happens in `artifacts`, and the image stage verifies it.

**`rootfs`** declares expectations, not implementation — `gen_desktop` builds the filesystem, but `gen_kernel` must guarantee the kernel can mount it. `readonly: true` with `overlay: tmpfs` (the kiosk pattern from Part I §5.4) additionally asserts `CONFIG_OVERLAY_FS` and `CONFIG_TMPFS`.

**`init`** selects the init system and which composed units are enabled or masked. `units_from: services` means the bundle's `services/` payload is authoritative; the `enable` list is a subset filter, and enabling a service not present in the bundle is an error rather than a dangling symlink.

**`emit.handoff`** writes `handoff.json`, the machine-readable contract: bundle path and digest, ABI versions, boot parameters, service list, table inventory, security posture summary, and the exception list from `cipher`. This file is what `gen_desktop --kernel-bundle` reads first.

---

## 22. `artifacts` — signing, attestation, and retention

```yaml
artifacts:
  sign: true
  signing:
    key: "${param.bundle_signing_key}"
    algo: ml-dsa-87
    hash: sha512
    format: detached
    timestamp: "http://timestamp.internal:3161"
    transparency: { enabled: true, log: "https://log.internal/gk", inclusion_proof: true }
  attest:
    enabled: true
    format: in-toto
    predicate: "slsa-provenance/v1"
    builder_id: "${meta.provenance.builder_id}"
    materials: [sources, imports, toolchain]
  sbom:
    format: spdx
    version: "2.3"
    include: [kernel, modules, firmware, lanes, components]
    licenses: true
  retention: 90d
  naming: "${meta.id}-${meta.version}-${param.target_arch}.gkb"
  debug_files: { separate: true, publish: false }
  reproducible_check: { enabled: true, rebuild: 2, compare: digest }
  publish_to:
    - { kind: object, connection: artifact-store, prefix: "bundles/${meta.channel}/" }
  verify:
    on_bundle: true
    on_publish: true
```

**`signing.algo`** is checked against `cipher.suite`: `ml-dsa-87` under `cnsa2`, `ecdsa-p384` or `rsa-3072`+ under `cnsa1`. **`format: detached`** produces `sig/bundle.sig` over the manifest and member digests; `embedded` is not supported for bundles because it would break the deterministic archive layout. **`timestamp`** adds an RFC 3161 timestamp so a signature remains verifiable after key expiry; set it to `null` for airgapped builds (Part IV §18.5 C) and record the absence as an exception. **`transparency`** submits the signature to an append-only log and stores the inclusion proof, which makes it impossible to sign a bundle for one customer and quietly sign a different one for another without detection.

**`attest`** produces an in-toto statement with a SLSA provenance predicate listing every material: source digests, pack versions, toolchain identity, and the effective document digest. This is the artifact that answers "what exactly went into this kernel?" without re-running the build. **`sbom`** produces SPDX covering the kernel, modules, firmware, runtime lanes, and generated components, with license expressions resolved — `gen_desktop` aggregates these and refuses to emit an image with unresolved licenses (Part I §3).

**`reproducible_check`** rebuilds the bundle N times and compares digests. It is expensive and SHOULD be a nightly CI lane rather than per-commit; when it fails, `gen_kernel.py diff --reproducible` bisects the divergence to a specific stage and file. **`retention`** governs local cleanup (`forever` for frozen channels); **`publish_to`** pushes to an object store connection, and `verify.on_publish` re-verifies the signature after upload to catch transport corruption.

---

## 23. Error catalog (Part IV stages)

| Code | Stage | Exit | Meaning | First action |
|---|---|---|---|---|
| `GK-CIPHER-001` | resolve | 13 | Algorithm below suite floor | Raise it, or declare a scoped exception |
| `GK-CIPHER-002` | seal | 9 | Entropy floor unmet | Add a hardware RNG or provision a seed file |
| `GK-CIPHER-003` | seal | 9 | Key handle unavailable / token locked | Check custody provider and PIN source |
| `GK-CIPHER-004` | resolve | 13 | One key reused across roles | Separate bundle/seal/module keys |
| `GK-CIPHER-005` | seal | 9 | Round-trip verification failed | Check recipients and binding values |
| `GK-CIPHER-006` | resolve | 13 | Exception without scope or reason | Add both; narrow the scope |
| `GK-CIPHER-010` | resolve | 2 | Legacy scalar PRNG seed | Remove it; use `seed_bits` + sources |
| `GK-JIT-001` | configure | 6 | BTF/BPF kconfig unmet | Set `debug_info: btf`, enable BPF symbols |
| `GK-JIT-002` | build | 7 | BPF object lacks CO-RE/BTF | Rebuild against target BTF |
| `GK-JIT-003` | build | 7 | Verifier rejection | Read verifier log at `log_level: 1` |
| `GK-JIT-004` | resolve | 2 | Map shape disagrees with connection | Align §13.4 and §19.1 declarations |
| `GK-JIT-005` | resolve | 2 | Unknown `jit_class` referenced | Define it in `sched_ext.classes` |
| `GK-JIT-006` | resolve | 13 | Unsigned program under `sec/*` | Sign it and add the keyring |
| `GK-PUB-001` | resolve | 2 | Listener lacks connection grant | Add gateway to `connections.grant` |
| `GK-PUB-002` | resolve | 13 | `auth: none` on non-loopback under `sec/*` | Enable mTLS or token auth |
| `GK-PUB-003` | publish | 11 | Route targets a non-exposed table | Set `webtable.exposed: true` |
| `GK-PUB-004` | publish | 11 | Handler exceeds declared inputs/outputs | Declare them or remove the access |
| `GK-PUB-005` | publish | 11 | Unsigned handler in table under `sec/*` | Sign on write |
| `GK-IMG-001` | image | 12 | ABI disagreement with desktop definition | Align all three ABI declarations |
| `GK-IMG-002` | image | 12 | Rootfs capability not in kernel/initramfs | Add the driver to `drivers_add` |
| `GK-IMG-003` | image | 12 | Expected service missing from bundle | Fix `services` or the desktop definition |
| `GK-IMG-004` | image | 12 | Referenced table absent or schema-incompatible | Pin `output.schema`; regenerate |
| `GK-ART-001` | bundle | 8 | Signature algorithm below suite floor | Use ML-DSA-87 under CNSA 2.0 |
| `GK-ART-002` | bundle | 8 | Reproducibility check diverged | Run `diff --reproducible` |
| `GK-ART-003` | bundle | 8 | Unresolved license expression in SBOM | Fix `meta.license` or a source license |

---# gen_kernel — Production Manual

## Part V — Operations

**Schema:** `genkernel/v1` · **Covers:** CLI, hooks, policy, inspection, change procedures, error index, recipes, reference tables

*Final part. Sections §24–§32 complete the manual. Everything referenced in Parts I–IV but not yet defined normatively is defined here.*

---

## 24. CLI reference — `gen_kernel.py`

### 24.1 Invocation and global flags

```
gen_kernel.py [global flags] <subcommand> [subcommand flags]
```

| Global flag | Purpose |
|---|---|
| `-f, --file PATH` | Document to load. Default: `gen_kernel.yaml` in CWD or nearest ancestor. |
| `-w, --workdir PATH` | Override `work/` location. Recorded in the manifest. |
| `--set KEY=VALUE` | Set an operator-scoped parameter. Repeatable. Typed and validated. |
| `--params-file PATH` | YAML/JSON map of parameter values. Lower precedence than `--set`. |
| `--label L` / `--unlabel L` | Add/remove labels for this run. Recorded in provenance. |
| `--profile NAME` | Force explicit profile selection (implies `select.order: explicit`). |
| `--cell AXIS=V,…` | Restrict a matrix run to one cell. Repeatable. |
| `--from STAGE` / `--to STAGE` | Bound the stage graph. |
| `--only STAGE` | Run one stage; **fails** if inputs unsatisfied (never auto-runs prerequisites). |
| `--offline` | Force `offline: true` on all sources and deny build network. |
| `--dry-run` | Resolve and plan; print what would happen; write nothing outside `state/`. |
| `--jobs N` | Override `build.jobs` for this run only. |
| `--verify-reproducible` | Rebuild and compare digests; implies `reproducibility: strict`. |
| `--full-report` | Include the `effective` section in config reports. |
| `--json` / `--quiet` / `--verbose` | Output control. `--json` emits JSONL events on stdout. |
| `--no-color` / `--log-file PATH` | Transcript control. |
| `--version` / `--schema-version` | Print orchestrator and supported schema versions. |

Global flags that change effective configuration (`--set`, `--label`, `--profile`, `--jobs`, `--offline`) are recorded in `provenance.json` under `invocation`. A bundle built with overrides is fully reproducible from its manifest: `gen_kernel.py rebuild --from-manifest <path>` reconstructs the exact invocation.

### 24.2 Subcommands

**`resolve`** — Evaluate imports, params, labels, and profiles; emit the effective document. Pure: no network, no writes outside `state/`. Flags: `--emit PATH`, `--origin` (annotate each leaf with its winning source), `--graph` (emit dependency graph as DOT/JSON). This is the subcommand to run after every edit; it is fast and catches most authoring errors.

**`plan`** — Everything `resolve` does, plus stage scheduling, cache-hit prediction, and cost estimation. Flags: `--matrix` (print the fan-out grid with per-cell estimates), `--emit PATH`, `--explain STAGE` (why a stage would or would not run). Run this before committing a document that will execute in CI.

**`fetch`** — Acquire all sources. Flags: `--prefetch-all` (include profile-conditional and matrix-conditional sources), `--source ID`, `--force` (re-download even on cache hit), `--mirror-order`. Recommended production pattern: `fetch --prefetch-all` online, then everything else `--offline`.

**`verify`** — Verify digests and signatures. Flags: `--source ID`, `--report PATH`, `--strict` (override trust policy for this run). A gate: later stages refuse unverified inputs regardless of what you ask for.

**`patch`** — Apply the patch series. Flags: `--check` (dry application, report rejects), `--series ID`, `--reject-dir PATH`.

**`config`** — Assemble `.config` through closure and assertions. Flags: `--check` (assert only, do not write), `--promote` (move the roundtrip capture into `kconfig.roundtrip.promote_to`), `--report PATH`, `--baseline PATH` (write a new drift baseline), `--diff` (compare to existing config).

**`menuconfig`** — Interactive configuration. Flags: `--editor menuconfig|nconfig|xconfig|gconfig`, `--capture PATH` (override the capture fragment), `--save delta|savedefconfig|full`. Never mutates packs, bases, or existing fragments (Part II §7.9).

**`build`** — Compile kernel and modules. Flags: `--target T` (repeatable), `--cell`, `--jobs N`, `--keep-going`, `--ccache-clear`, `--verbose-commands`.

**`modules`** — Module post-processing, signing, initramfs. Flags: `--sign-only`, `--initramfs-only`, `--generator NAME`.

**`codegen`** — Invoke `gc_codegen.py` for `components` and `containers`. Flags: `--component ID`, `--emit cpp|hpp|cppux-plugin|tables|cx`, `--platform P`, `--compiler C`, `--abi-check-only`, `--golden` (run golden tests).

**`compose`** — Invoke `gen_data_component` to produce service manifests and units. Flags: `--service ID`, `--emit-units`, `--graph`, `--check-permissions`.

**`seal`** — Invoke `gcgen`. Flags: `--component ID`, `--recipients LIST`, `--verify-only`, `--reseal` (force re-seal after key rotation), `--custody PROVIDER`.

**`publish`** — Produce the gen_webserver container definition. Flags: `--listener NAME`, `--compile jit|aot|interp`, `--handler ID`, `--check-routes`, `--emit PATH`.

**`bundle`** — Assemble and sign `kernel.gkb`. Flags: `--out PATH`, `--sign/--no-sign`, `--attest/--no-attest`, `--sbom`, `--name TEMPLATE`.

**`image`** — Verify the handoff contract and emit `handoff.json`. Flags: `--desktop PATH`, `--verify-only`, `--invoke` (actually call `gen_desktop`'s image stage), `--emit PATH`. Without `--invoke` this is a pure contract check, which is the right default in CI.

**`all`** — Run the full graph. Flags: `--from`, `--to`, `--continue-on-error` (CI coverage mode; never for production).

**`lint`** — Static validation without execution. Flags: `--strict`, `--rule ID`, `--ignore ID`, `--format text|json|sarif`. See §27.1.

**`doctor`** — Environment diagnosis: toolchains, host tools, keyring availability, custody providers, ccache, BPF tooling, disk space, network reachability. Flags: `--fix` (apply safe remediations only), `--report PATH`.

**`show`** — Inspection. Flags: `--params`, `--effective`, `--origin`, `--profiles`, `--labels`, `--facts`, `--graph`, `--symbol CONFIG_X`, `--datapoint NAME`, `--service ID`, `--query-plan`, `--matrix`, `--bundle PATH`. This is the most-used subcommand in daily work; §27.2 lists the reflexes.

**`diff`** — Comparison. Flags: `--config`, `--baseline PATH`, `--bundle A B`, `--reproducible`, `--plan A B`, `--effective A B`.

**`clean`** — Remove work products. Flags: `--stage STAGE`, `--cache`, `--all`, `--keep-dl`, `--dry-run`. Never touches `keys/` or committed baselines.

**`pack`** — Pack authoring. Flags: `init`, `validate`, `publish`, `list`, `resolve`, `--version V`. Develop a pack as a `path:` import, then `pack publish` to cut a versioned release.

**`keys`** — Custody operations. Flags: `list`, `test`, `rotate`, `revoke`, `escrow`, `audit`, `--role bundle_signing|component_seal|module_signing`. Private material never leaves the provider.

**`rebuild`** — Reproduce a prior build. Flags: `--from-manifest PATH`, `--verify` (compare digest to the original).

### 24.3 Environment

| Variable | Effect |
|---|---|
| `GENKERNEL_PACKS` | Colon-separated pack search path, prepended to defaults. |
| `GENKERNEL_WORKDIR` | Default work directory (overridden by `--workdir`). |
| `SOURCE_DATE_EPOCH` | Consulted only if `meta.provenance.epoch` is absent and policy permits. |
| `GENKERNEL_CUSTODY_AGENT` | Socket path for the `agent` custody provider. |
| `GENKERNEL_OFFLINE` | Equivalent to `--offline`. |

Any other environment variable referenced in the document MUST appear in `policies.env_allow`; the build environment itself is constructed from a closed allowlist (Part II §8.5), not inherited.

---

## 25. `hooks` — lifecycle callbacks

Hooks are the only place imperative behavior is permitted, and they are deliberately constrained: declared, digest-pinned, sandboxed, and recorded.

```yaml
hooks:
  defaults:
    shell: none
    sandbox: strict
    timeout: 5m
    network: deny
    record: true
  events:
    - id: pre-configure
      at: configure:before
      run: tools/check-fragments.py
      args: ["--report", "work/out/reports/fragment-check.json"]
      sha256: "aa11…"
      env: { GK_STAGE: configure }
      on_fail: abort
    - id: custom-initramfs
      at: modules:initramfs
      when: "modules.initramfs.generator == 'custom'"
      run: tools/make-initramfs.sh
      args: ["${var.objdir}", "${artifact.initramfs.path}"]
      timeout: 10m
      sandbox: standard
      on_fail: abort
    - id: post-bundle
      at: bundle:after
      run: tools/notify.py
      network: allow
      on_fail: warn
```

**`at`** is `stage:before`‖`stage:after`‖`stage:error` for any stage in Part I §1.2, plus the special points `modules:initramfs`, `codegen:emit`, and `bundle:manifest`. **`run`** is an executable path — never a shell string. **`args`** is an argv list with interpolation. **`sha256`** pins the script; an unpinned hook is refused under `ops/reproducible` and warns otherwise.

**`sandbox`** uses the service presets (Part III §12.8). **`network`** defaults `deny`; a hook that needs network must say so and is recorded in the manifest's exposure list. **`timeout`** bounds execution. **`on_fail`** is `abort`‖`warn`‖`ignore`. **`record: true`** captures stdout/stderr and exit status into `provenance.json`, which means a hook that modifies artifacts is auditable.

**Hooks that modify build outputs are the primary reproducibility hazard in the schema.** `lint` rule `GK-HOOK-001` flags any hook at a `:after` point that writes into `out/` without declaring `outputs`, and `--verify-reproducible` will catch the rest. Prefer expressing intent declaratively; reach for a hook only when the factory genuinely has no option for what you need — and when you do, consider whether the option should exist instead.

---

## 26. `policies` — guardrails and denials

`policies` is the root-level constraint section referenced throughout the manual. It never enables capability; it only restricts it. Policy denials exit 13 and are never downgradable by a profile.

```yaml
policies:
  schema_compat: strict            # strict | minor-warn
  env_allow: [HOME, GENKERNEL_PACKS, CI]
  portable: true
  lock: [cipher.suite, kconfig.assert]
  strict_deprecations: true

  label_namespaces: [hw, use, sec, rt, ops, lane, form]
  allow_unknown_labels: false

  fetch:
    retries: 3
    timeout: 120s
    concurrency: 4
    proxy: null
    allow_schemes: [https, file]
  allow_moving_ref: false
  require_digest: true
  hash_alg: [sha384, sha512]
  allow_optional_fragments: false

  verification:
    trust: strict
    keyring_sources: [document, pack]
    allow_keyserver: false
    expiry: warn
    revocation: fail
    min_rsa_bits: 3072
    require_pqc_when: "label.sec.cnsa2"

  secrets:
    providers: [pkcs11, agent]
    deny_inline: true
    file: { root: /etc/genkernel/keys, mode: "0600", require_encrypted_mount: true }
    pkcs11: { module: /usr/lib/softhsm/libsofthsm2.so, token: "gk-prod" }

  allow_unsupported_opt: false
  allow_custom_suites: false
  experimental_toolchains: false
  strict_module_abi: true
  allow_hooks_writing_out: false
  channel_gates:
    stable:  { require_sign: true, require_attest: true, deny_experimental: true }
    frozen:  { require_sign: true, require_attest: true, retention: forever, deny_network: true }
```

**`lock`** is the most operationally useful key: it lists option paths that no profile, import, or CLI flag may change. Lock `cipher.suite` and your hardening assertions and you have made the security posture structurally immune to accidental specialization. **`portable`** rejects absolute paths outside declared roots (Part I §4.2). **`strict_deprecations`** turns deprecation warnings into errors, which is how you keep a large document family from accumulating legacy spellings.

**`channel_gates`** binds policy to `meta.channel`, so promotion from `testing` to `stable` automatically tightens signing, attestation, and experimental-feature requirements without anyone remembering to edit the document. This is the mechanism that makes "channel" meaningful rather than decorative.

**`allow_hooks_writing_out`** defaults false and SHOULD stay false; when a hook must write outputs, declare them explicitly and set this true for that document only, with a review record.

---

## 27. Inspection and validation workflows

### 27.1 `lint`

`lint` performs static validation with no execution. Rule families:

| Family | Examples |
|---|---|
| `GK-META-*` | Identity/version collisions, missing SPDX license, unpinned epoch |
| `GK-PARAM-*` | Unused params, deprecated spellings, scope violations, unguarded conditionals |
| `GK-REF-*` | Dangling refs, direction violations, unreachable services |
| `GK-PROF-*` | Priority collisions, unreachable profiles, conflicting matches |
| `GK-KCFG-*` | Unknown symbols, fragments asserting unavailable symbols, missing assertions |
| `GK-SEC-*` | Inline secrets, `verify: none`, unsigned programs, missing suite floors |
| `GK-HOOK-*` | Unpinned hooks, hooks writing `out/`, network-enabled hooks |
| `GK-REPRO-*` | Unpinned sources, moving refs, missing epoch, nondeterministic flags |

`--format sarif` integrates with code-scanning UIs. Run `lint --strict` in pre-commit and CI; it is sub-second on a typical document.

### 27.2 `show` — the five reflexes

1. **"My option didn't take effect."** → `show --effective --origin`. Every leaf annotated with its winning source and the precedence rule that applied.
2. **"Why is this symbol set?"** → `show --symbol CONFIG_X`. Full chain: requesting fragment and line, priority, overrides, closure decision.
3. **"What is wired to what?"** → `show --graph`. Services, connections, datapoints, tables, with direction arrows.
4. **"Which profile is active and why?"** → `show --profiles --labels`. Matched selectors, priorities, merge order, conflicts.
5. **"What can an operator change?"** → `show --params`. Typed, documented, scope-annotated parameter help.

Two more worth knowing: `show --query-plan` for federated UDB queries (Part III §13.5), and `show --bundle PATH` to inspect a built artifact's manifest, security posture, exceptions, and exposure list without unpacking it.

### 27.3 `diff`

`diff --config` compares requested vs effective vs captured. `diff --baseline` compares against a committed drift baseline. `diff --bundle A B` compares two bundles member-by-member including manifest, config, service set, table schemas, and security posture — this is the tool for answering "what actually changed between these two releases?" `diff --reproducible` bisects a reproducibility divergence to a stage and file. `diff --plan A B` explains why two runs scheduled differently.

### 27.4 `doctor`

Checks host toolchains against `version_min`, presence and version of `pahole`/`bpftool`/`depmod`/initramfs generators, keyring readability, custody provider reachability and token lock state, ccache configuration, BPF filesystem mount, disk space against estimated build cost, and network reachability of declared mirrors. `--fix` applies only safe remediations (creating cache directories, adjusting ccache size); it never touches keys or documents.

---

## 28. Change procedures (day-2 operations)

**Bumping a kernel point release.** Update `sources.linux.version` and `sha256`; run `fetch verify`; run `config --check` and read the drift report. Point-release drift is fatal by default (Part II §7.10) — investigate every drifted symbol before re-baselining. Then `build`, `diff --bundle` against the previous release, and re-baseline with `config --baseline` only after review.

**Bumping a kernel series.** Expect symbol churn. Set `kconfig.drift.on_series_change: warn`, review the full `dropped` and `unmet` report sections, update `meta.upstream.series`/`abi`, check `modules.out_of_tree[].abi_window`, re-verify BPF programs against the new BTF (`jit` build performs this), and re-baseline deliberately. Bump `meta.version`, reset `revision` to 1.

**Adding a service.** Declare the component, the service, its datapoints and connections, and grants on every connection it uses. Run `show --graph` to confirm the wiring, `compose --check-permissions` to confirm table access, and `image --verify-only` to confirm the desktop definition agrees. A new service that nothing references is a lint warning, not an error — but it is dead weight in the image.

**Promoting a menuconfig change.** `menuconfig` → review `menuconfig.delta.yaml` → decide whether the change is local or reusable. Local: leave it in the capture fragment. Reusable: set `roundtrip.promote_to` and run `config --promote`, then `pack validate` and `pack publish`.

**Rotating keys.** `keys rotate --role bundle_signing` schedules rotation with the configured overlap; `seal --reseal` re-seals cached components if `re_seal_on_rotate` is set; `keys audit` confirms the operation log. On compromise, `keys revoke` immediately adds the key to the manifest revocation list and forces rotation — `gen_desktop` refuses revoked signers.

**Adding a machine class.** Add labels to `meta.labels` or a new document; write a profile with a `match` selector and a distinct `priority`; run `show --profiles` to confirm no collision; run `plan --matrix` if fanning out. Do not clone an entire document to change three options — that is what profiles are for.

**Handling a reproducibility failure.** `--verify-reproducible` → `diff --reproducible` → the report names the stage and file. The usual causes, in frequency order: unpinned epoch, `prefix_map` disabled, ccache sloppiness misconfigured, an autogenerated module signing key (`save_key`), a hook writing outputs, or a moving source ref.

---

## 29. Exit codes and consolidated error index

### 29.1 Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 2 | Schema or validation error (unknown key, bad type, lint failure) |
| 3 | Resolution error (labels, profiles, precedence, cycles) |
| 4 | Fetch or network error |
| 5 | Verification error (digest, PGP, trust policy) |
| 6 | Configure error (Kconfig assembly, closure, assertions) |
| 7 | Build error (compile, link, BPF verification, size checks) |
| 8 | Packaging error (bundle assembly, signing, SBOM, reproducibility) |
| 9 | Sealing or cipher error (entropy, custody, round-trip) |
| 10 | Services or codegen error |
| 11 | Publish error (routes, handlers, listeners) |
| 12 | Image handoff contract error |
| 13 | Policy denial |
| 64 | Usage error (bad flags) |
| 70 | Internal error (bug; report with `--verbose` transcript) |

### 29.2 Error index by domain

| Domain | Codes | Part |
|---|---|---|
| Document / meta | `GK-META-002` | I §3 |
| Parameters | `GK-PARAM-010` | I §4.3 |
| References | `GK-REF-001` | I §4.2 |
| Profiles | `GK-PROF-003` | I §5.2 |
| Kconfig | `GK-KCFG-001` … `010` | II §7.12 |
| Build | `GK-BUILD-001` … `007` | II §8.6 |
| Modules | `GK-MOD-001` … `005` | II §9 |
| Runtime lanes | `GK-RT-001` … `004` | II §10.5 |
| Services | `GK-SVC-001` … `006` | III §17 |
| Connections | `GK-CONN-001` … `007` | III §17 |
| Datapoints | `GK-DP-001` … `006` | III §17 |
| Components | `GK-COMP-001` … `004` | III §17 |
| Containers / tables | `GK-CONT-001` … `002`, `GK-TBL-001` | III §17 |
| Cipher / sealing | `GK-CIPHER-001` … `006`, `010` | IV §23 |
| System JIT | `GK-JIT-001` … `006` | IV §23 |
| Publishing | `GK-PUB-001` … `005` | IV §23 |
| Image handoff | `GK-IMG-001` … `004` | IV §23 |
| Artifacts | `GK-ART-001` … `003` | IV §23 |
| Hooks / lint | `GK-HOOK-001`, `GK-SEC-*`, `GK-REPRO-*` | V §25, §27.1 |

---

## 30. Recipes

### 30.1 Workstation — AMD, gaming, CNSA 2.0, JVM telemetry

```yaml
schema: genkernel/v1
meta:
  id: wk-main
  name: "Workstation Kernel — Main"
  version: 6.12.8-gk1
  revision: 1
  license: GPL-2.0-only
  channel: stable
  labels: [hw/x86_64, hw/gpu-amdgpu, hw/nvme, use/desktop, use/gaming, sec/cnsa2, lane/jvm]
  upstream: { series: "6.12", abi: "6.12.x" }
  provenance: { epoch: 1767225600, reproducibility: strict }

imports:
  - { pack: kconfig/hardened-base, version: "2.4.1", as: hard }

params:
  target_arch: { type: arch, default: x86_64 }
  hz: { type: int, choices: [250, 300, 1000], default: 1000 }
  module_signing_key: { type: ref<secret>, required: true, scope: document }
  bundle_signing_key: { type: ref<secret>, required: true, scope: document }

vars:
  objdir: "work/obj/${param.target_arch}/gaming"
  krel: "${source.linux.version}-gk${meta.revision}"

sources:
  linux:
    kind: kernel-tarball
    version: 6.12.8
    mirrors: ["https://cdn.kernel.org/pub/linux/kernel/v6.x/"]
    sha384: "…"
    verify: { pgp: { keyring: keys/kernel-developers.pgp, signers: ["647F…693E"], trust: strict } }
  firmware:
    kind: firmware-bundle
    version: "20251201"
    subsets: [amdgpu]
    sha384: "…"

kconfig:
  base: defconfig
  packs: [{ pack: kconfig/hardened-base, version: "2.4.1", select: [core, lockdown], with: { level: 2 }, priority: 70 }]
  fragments:
    - { path: fragments/amdgpu.cfg, priority: 10 }
    - { path: fragments/preempt-latency.cfg, priority: 30 }
    - { path: fragments/sched-ext.cfg, priority: 35 }
  set: { CONFIG_HZ: "${param.hz}", CONFIG_PREEMPT: y, CONFIG_SCHED_CLASS_EXT: y, CONFIG_DEBUG_INFO_BTF: y, CONFIG_MODULE_SIG_FORCE: y }
  assert:
    - "CONFIG_SCHED_CLASS_EXT == y"
    - "CONFIG_MODULE_SIG_FORCE == y"
    - { predicate: no_unmet, symbols: [CONFIG_DRM_AMDGPU, CONFIG_NVME_CORE] }
    - { predicate: firmware_present, for: [CONFIG_DRM_AMDGPU] }
  roundtrip: { capture: fragments/90-local.cfg, save: delta }
  drift: { baseline: baselines/wk-main-6.12.config, policy: fail }

build:
  toolchain: clang-lto
  arch: "${param.target_arch}"
  jobs: "${min(cpu_count(), 24)}"
  flags: { lto: thin, cfi: true, prefix_map: true }
  debug_info: btf
  btf: { enabled: true, modules: true, pahole_min: "1.25" }
  targets: [bzImage, modules]
  out: "${var.objdir}"
  localversion: "${var.krel}"
  host_tools: [bpftool]
  reproducibility: strict
  network: deny
  ccache: { enabled: true, max_size: 40G }

modules:
  signing: { enabled: true, key: "${param.module_signing_key}", hash: sha512, algo: ecdsa-p384, enforce: true }
  initramfs: { generator: dracut, host_only: false, modules_add: [nvme, dm-crypt], drivers_add: [nvme, amdgpu], early_microcode: true, size_bound: 64MiB }

connections:
  sysfs: { kind: sysfs, role: client, allow_paths: ["/class/drm/**", "/class/hwmon/**"], read_only: true, cache: { ttl: 250ms }, grant: [hw-collector] }
  mapdb-main: { kind: mapdb, role: client, path: "/var/lib/gk/main.mapdb", durability: { sync: periodic, interval: 5s, wal: true }, grant: [telemetry, publish-gw] }
  ebpf-maps: { kind: ebpf-map, role: peer, pin_root: /sys/fs/bpf/gk, maps: { sched_stats: { type: percpu_hash, key: u32, value: "struct sched_stat", entries: 1024 } }, grant: [system-jit] }

datapoints:
  gpu_temp: { kind: gauge, type: float, direction: in, unit: degC, scale: 0.001, deadband: 0.5, sample_rate: 1Hz, bind: { connection: sysfs, path: "/sys/class/drm/card0/device/hwmon/*/temp1_input" }, persistence: mapdb, connection_ref: mapdb-main, retention: 30d }
  sched_latency_ns: { kind: gauge, type: int, direction: in, unit: s, scale: 0.000000001, trigger: on-change, bind: { connection: ebpf-maps, map: sched_stats, key: 0, field: latency_ns }, persistence: ring }

services:
  - { id: hw-collector, kind: data-component, runtime: native, component: hw-collector-core, requires: [connections.sysfs], datapoints: { consume: [gpu_temp], expose: [collector_health] }, sandbox: strict, limits: { memory_max: 128M }, lifecycle: { notify: ready }, install: { enabled: true, wanted_by: multi-user } }
  - { id: telemetry, kind: data-component, runtime: jvm, personality: telemetry-jvm, requires: [connections.mapdb-main], tables: [containers.main.tables.telemetry], sandbox: strict, limits: { memory_max: 512M }, install: { enabled: true, wanted_by: multi-user } }
  - { id: system-jit, kind: data-component, runtime: llvm, personality: policy-llvm, requires: [connections.ebpf-maps], sandbox: strict, scheduling: { sched_policy: ext, jit_class: interactive }, install: { enabled: true, wanted_by: multi-user } }

runtime:
  lanes:
    jvm: { enabled: true, source: jdk-21-jlink, version: "21.0.5", abi: jni/v1, image: { kind: jlink, modules: [java.base, java.logging] }, sealed: true }
    llvm: { enabled: true, source: llvm-runtime-18, abi: llvm-c/v2, jit: { engine: orc, opt: 2 }, sealed: true }
  personalities:
    - { id: telemetry-jvm, lane: jvm, entry: "com.amatarazzo.telemetry.Main", services: [telemetry], isolation: strict }
    - { id: policy-llvm, lane: llvm, entry: policy_main, services: [system-jit], isolation: strict }
  bridge: { cppux_abi: cppux/v2, symbol_visibility: hidden }

jit:
  enabled: true
  service: system-jit
  sched_ext:
    program: sched-main
    mode: gaming
    classes: { interactive: { priority: high, slice: 1ms, preempt: true, weight: 800 }, batch: { priority: low, slice: 20ms, weight: 50 } }
    fallback: { on_error: cfs, on_stall: cfs, watchdog: 3s }
  ebpf: { programs: [{ id: sched-main, kind: sched_ext, source: scx_lavd, version: "1.2.0", mode: gaming, signed: true }], pin: true }
  policy: { inputs: [datapoints.sched_latency_ns], outputs: [connections.ebpf-maps], loop: { interval: 50ms, hysteresis: 3 }, guards: { max_cpu_share: "85%", latency_budget: 3ms } }
  safety: { require_signed_programs: true, keyring: keys/bpf-signers.pgp }

containers:
  main:
    kind: gencontainer
    backends: { mapdb: { connection: mapdb-main, primary: true } }
    tables:
      telemetry:
        materialization: table
        schema: [{ name: ts, type: datetime }, { name: sensor, type: string }, { name: value, type: float }, { name: quality, type: enum, states: [good, stale, error] }]
        primary_key: [sensor, ts]
        partition: { by: ts, granularity: 1d }
        retention: 30d
        hydrate_from: [datapoints.gpu_temp]
        permissions: { read: [telemetry, publish-gw], write: [telemetry] }

cipher:
  suite: cnsa2
  hybrid: true
  prng: { seed_bits: 512, seed_sources: [{ kind: getrandom, weight: 2 }, { kind: pkcs11, token: "gk-prod", bytes: 64 }], combine: hkdf-sha384, min_entropy_bits: 384 }
  keys: { custody: pkcs11, handles: { bundle_signing: "pkcs11:…bundle-sign", component_seal: "pkcs11:…comp-seal", module_signing: "pkcs11:…mod-sign" } }
  sealing: { enabled: true, recipients: [bundle, host, operator], bind: [meta.id, meta.version, manifest_digest], verify_on_seal: true }
  policy: { exceptions: [{ id: kernel-module-signature, scope: modules.signing, algorithms: [ecdsa-p384], reason: "Kernel supports ECDSA/RSA module signatures only." }] }

image:
  handoff: gen_desktop
  bundle_id: "${meta.id}"
  desktop_definition: ../gen_desktop/desktop.yaml
  abi: cppux/v2
  verify_handoff: true
  boot: { loader: systemd-boot, entry_title: "${meta.name} (${var.krel})", timeout: 5s }
  init: { system: systemd, enable: [hw-collector, telemetry, system-jit] }

artifacts:
  sign: true
  signing: { key: "${param.bundle_signing_key}", algo: ml-dsa-87, hash: sha512 }
  attest: { enabled: true, format: in-toto, predicate: "slsa-provenance/v1" }
  sbom: { format: spdx, version: "2.3" }
  retention: 90d
```

### 30.2 Laptop — deltas from the workstation document

```yaml
meta:
  labels: [hw/x86_64, hw/gpu-intel, form/laptop, use/desktop, sec/cnsa2, rt/latency]
profiles:
  laptop:
    match: "form/laptop"
    priority: 25
    overlay:
      kconfig:
        fragments.append: [fragments/power-topdown.cfg, fragments/wifi.cfg]
        set: { CONFIG_HZ: 300, CONFIG_CPU_FREQ_DEFAULT_GOV_SCHEDUTIL: y, CONFIG_SUSPEND: y }
      sources: { firmware: { subsets: [iwlwifi, i915] } }
      datapoints:
        battery_pct: { kind: gauge, type: int, direction: in, unit: "%", bind: { connection: sysfs, path: "/sys/class/power_supply/BAT0/capacity" }, deadband: 1 }
      services:
        - { id: power-policy, kind: data-component, runtime: native, requires: [connections.sysfs], datapoints: { consume: [battery_pct] }, sandbox: strict, install: { enabled: true, wanted_by: multi-user } }
      jit:
        sched_ext: { program: sched-main, mode: powersave, classes: { interactive: { slice: 4ms, weight: 200 }, background: { slice: 40ms, weight: 10, max_cpu_share: "20%" } } }
        ebpf: { programs: [{ id: sched-main, kind: sched_ext, source: scx_bpfland, version: "1.1.0", mode: powersave, signed: true }] }
        policy: { loop: { interval: 250ms, hysteresis: 4 }, guards: { max_cpu_share: "70%" } }
```

### 30.3 Server — throughput, RDMA, reporting, internal mTLS gateway

```yaml
meta: { id: srv-main, version: 6.12.8-gk1, channel: stable, labels: [hw/x86_64, hw/rdma, use/server, sec/cnsa2, ops/reproducible] }
kconfig:
  base: defconfig
  merge: { strategy: strict }
  packs: [{ pack: kconfig/hardened-base, version: "2.4.1", select: [core, lockdown, lsm, audit], with: { level: 3 }, priority: 70 }]
  fragments: [{ path: fragments/server-sched.cfg, priority: 40 }, { path: fragments/rdma.cfg, when: "label.hw.rdma", priority: 12 }]
  set: { CONFIG_HZ: 250, CONFIG_PREEMPT_VOLUNTARY: y, CONFIG_MODULE_SIG_FORCE: y }
  unset: [CONFIG_DEBUG_FS, CONFIG_KEXEC, CONFIG_PROC_KCORE, CONFIG_DEVMEM]
  assert: ["CONFIG_SECURITY_LOCKDOWN_LSM == y", "CONFIG_AUDIT == y && CONFIG_AUDITSYSCALL == y"]
build: { toolchain: clang-lto, flags: { lto: thin, cfi: true, prefix_map: true }, debug_info: btf, reproducibility: strict, network: deny }
jit:
  sched_ext: { program: sched-main, mode: server, classes: { batch: { slice: 20ms, weight: 200 }, interactive: { slice: 5ms, weight: 100 } } }
  ebpf: { programs: [{ id: sched-main, kind: sched_ext, source: scx_rusty, version: "1.0.4", mode: server, signed: true }] }
connections:
  warehouse-sql: { kind: sql, role: client, driver: postgres, uri: "postgresql://db.internal:5432/gk", auth: { mode: secret, secret: "${param.warehouse_dsn_secret}" }, tls: { verify: strict, ca: certs/internal-ca.pem }, read_only: true, grant: [reporting] }
  publish-https: { kind: https, role: server, grant: [publish-gw] }
publish:
  enabled: true
  listeners: { internal: { bind: "10.0.0.5:8443", connection: publish-https, tls: { cert: certs/gw.pem, key: "${param.gw_key_secret}", client_ca: certs/internal-ca.pem, mtls: true }, auth: { mode: mtls, allow_groups: [gk-admin] }, rate_limit: { rps: 100 } } }
  routes: [{ path: "/api/summary", kind: cx, handler: hourly_summary, methods: [GET] }, { path: "/health", kind: builtin, handler: health }]
  cxscript: { storage: table, table: containers.main.tables.cx_handlers, compile: jit, sandbox: strict, handlers: [{ id: hourly_summary, source: cx/summary.cx, methods: [GET], tables: [containers.main.tables.hourly_summary], cache: { ttl: 60s } }] }
```

### 30.4 Edge kiosk — read-only, no modules, static publishing

```yaml
meta: { id: kiosk-edge, version: 6.12.8-gk1, channel: stable, labels: [hw/arm64, form/sbc, use/kiosk, sec/cnsa2, ops/airgap] }
params: { target_arch: { type: arch, default: arm64 } }
kconfig:
  base: allnoconfig
  fragments: [{ pack: minimal/core, priority: 10 }, { path: fragments/kiosk-drivers.cfg, priority: 15 }, { path: fragments/ro-root.cfg, priority: 50 }]
  set: { CONFIG_MODULES: n, CONFIG_DEVTMPFS_MOUNT: y, CONFIG_TMPFS: y, CONFIG_OVERLAY_FS: y, CONFIG_BINFMT_ELF: y }
  assert: ["CONFIG_MODULES == n", { predicate: module_consistency }, { predicate: size_bound, max_image: 12MiB }]
build: { toolchain: gcc, arch: arm64, cross_compile: "aarch64-linux-gnu-", flags: { opt: "-Os", prefix_map: true }, debug_info: reduced, targets: [Image, dtbs], checks: { max_image: 12MiB } }
modules: { policy: minimal, signing: { enabled: false }, initramfs: { generator: builtin, filesystems: [ext4, overlay], size_bound: 8MiB } }
services:
  - { id: kiosk-shell, kind: plugin, runtime: cppux, abi: cppux/v2, component: kiosk-ui, restart: always, sandbox: standard, scheduling: { sched_policy: ext, jit_class: interactive }, install: { enabled: true, wanted_by: graphical } }
publish:
  mode: static
  listeners: { local: { bind: "127.0.0.1:8080", connection: publish-http, auth: { mode: none } } }
  routes: [{ path: "/", kind: static, root: assets/kiosk, immutable: true }, { path: "/content", kind: table, table: containers.main.tables.content, render: json }]
  cxscript: { storage: bundle, handlers: [] }
image: { rootfs: { readonly: true, overlay: tmpfs }, boot: { loader: uboot } }
```

### 30.5 Airgapped build — two-phase workflow

```yaml
profiles:
  airgap:
    match: "ops/airgap"
    priority: 90
    overlay:
      sources: { linux: { offline: true, cache: /srv/gk-mirror } }
      build: { network: deny, reproducibility: strict }
      publish: { enabled: false }
      artifacts: { signing: { timestamp: null }, retention: forever, attest: true }
      policies: { secrets: { providers: [pkcs11] }, fetch: { allow_schemes: [file] } }
```

```
# Phase 1, online
gen_kernel.py fetch --prefetch-all
gen_kernel.py doctor
# Phase 2, offline (transfer work/dl and work/cache to the signing station)
gen_kernel.py all --offline --from verify --to bundle
gen_kernel.py image --verify-only
```

### 30.6 Cross-arch matrix and CI lanes

```yaml
params:
  target:
    type: matrix
    axes: { arch: [x86_64, arm64], variant: [latency, throughput] }
    exclude: [{ arch: arm64, variant: throughput }]
build:
  arch: "${param.target.arch}"
  cross_compile: "${if(param.target.arch == 'arm64', 'aarch64-linux-gnu-', '')}"
  jobs: "${max(cpu_count() / 4, 4)}"
  matrix_parallel: 2
  out: "work/obj/${param.target.arch}/${param.target.variant}"
profiles:
  ci-fast:
    match: "ops/ci"
    overlay:
      artifacts: { sign: false, attest: false, retention: 7d }
      jit: { dry_run: true }
      kconfig: { drift: { policy: warn } }
  ci-nightly:
    match: "ops/ci && use/build"
    overlay:
      artifacts: { reproducible_check: { enabled: true, rebuild: 2, compare: digest } }
      build: { reproducibility: strict }
```

```
gen_kernel.py plan --matrix
gen_kernel.py all --cell arch=arm64,variant=latency
gen_kernel.py all --profile ci-nightly --verify-reproducible
```

---

## 31. Reference tables

### 31.1 Type catalog (consolidated)

| Family | Types |
|---|---|
| Scalars | `string`, `text`, `bool`, `int`, `float`, `hex`, `percent` |
| Quantities | `bytesize`, `duration`, `frequency`, `cpuset`, `numa` |
| Kernel domain | `tristate`, `kconfig_symbol`, `kconfig_expr`, `arch`, `toolchain`, `kernel_version`, `compression`, `hash_alg` |
| Versioning | `semver`, `semver_range` |
| Addresses / IDs | `path`, `dir`, `file`, `glob`, `url`, `uri`, `hostname`, `email`, `uuid`, `ip`, `cidr`, `port`, `mac`, `keyid`, `algo`, `cron`, `date`, `datetime`, `regex` |
| References | `ref<service>`, `ref<connection>`, `ref<datapoint>`, `ref<component>`, `ref<container>`, `ref<table>`, `ref<source>`, `ref<artifact>`, `ref<secret>`, `ref<profile>`, `ref<pack>` |
| Composites | `list<T>`, `map<K,V>`, `struct`, `oneof`, `matrix`, `labelset`, `selector`, `any` |

`frequency` coerces `10Hz`, `0.2Hz`, `1/min`, `1/h` to a float in hertz; it belongs to the quantity family and is used almost exclusively by datapoints and policy loops.

### 31.2 Label vocabulary

| Namespace | Values in common use |
|---|---|
| `hw/` | `x86_64`, `arm64`, `riscv64`, `gpu-amdgpu`, `gpu-intel`, `gpu-nvidia`, `nvme`, `rdma`, `wifi` |
| `use/` | `desktop`, `gaming`, `server`, `kiosk`, `edge`, `build` |
| `sec/` | `cnsa1`, `cnsa2`, `lockdown`, `airgap` |
| `rt/` | `latency`, `preempt-full`, `throughput`, `deterministic` |
| `ops/` | `ci`, `airgap`, `reproducible`, `debug` |
| `lane/` | `jvm`, `llvm`, `msil`, `lowl` |
| `form/` | `laptop`, `rack`, `sbc`, `handheld` |

### 31.3 Stage → artifact map

| Stage | Primary outputs |
|---|---|
| resolve / plan | `plan.json`, effective document |
| fetch / verify | `work/dl/`, `verify.report.yaml` |
| patch | `work/src/<tree>/` |
| configure | `.config`, `config.report.yaml` |
| build | `vmlinuz`, modules, `System.map`, dtbs, BPF objects |
| modules | signed modules, `initramfs.img` |
| codegen | C++ sources, cppux plugins, `work/out/tables/` |
| compose | `services/` manifests and units |
| seal | `components/*.gc` |
| publish | gen_webserver container definition |
| bundle | `kernel.gkb`, `sig/`, `sbom.spdx.json`, `provenance.json` |
| image | `handoff.json` (and the disk image, if `--invoke`) |

---

## 32. Glossary

**Bundle (`kernel.gkb`)** — The signed, deterministic artifact `gen_kernel` produces and `gen_desktop` consumes. **Pack** — A versioned, digest-pinned bundle of Kconfig fragments, service templates, and datapoint definitions. **Profile** — A label selector plus an overlay. **Label** — A `namespace/value` fact or intent. **Lane** — A managed runtime (JVM, LLVM, MSIL, lowl) carried as a verified payload. **Personality** — A binding of a lane to an entry point, payload, and services. **Connection** — A transport descriptor. **Datapoint** — A typed, directional signal bound to a connection. **Service** — A composed unit with a lifecycle. **Component** — A generated C++/cppux artifact from hybrid sources. **Container** — A GenContainer facade spanning MapDB, Universal DB, Entity Editor, and WebTableSystem. **Sealing** — gcgen encryption bound to product identity and manifest digest. **System JIT** — The eBPF/sched_ext policy layer. **Handoff** — The verified contract by which the bundle passes to `gen_desktop`.

---

## End of manual

Parts I–V are complete: §0–§6 foundations and inputs, §7–§10 configuration and compilation, §11–§17 the data fabric, §18–§23 trust and delivery, §24–§32 operations.

Three things would make this manual exact against your tree rather than canonical against the described schema, and I can do any of them next:

1. **Alias reconciliation** — send the option spellings that differ (or the schema-validation portion of `gen_kernel.py`) and I'll fold them in as documented aliases with deprecation notes, rather than leaving two vocabularies in circulation.
2. **Single-file assembly** — merge all five parts into one `gen_kernel.md` with a generated table of contents, cross-reference anchors, and the source listings still excluded.
3. **Machine-readable schema** — emit a JSON Schema for `genkernel/v1` matching this manual, so `lint` and editor completion enforce exactly what the document describes.

