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

