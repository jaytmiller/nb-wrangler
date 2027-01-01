**v0.10.0** (unreleased) change notes (since v0.9.5):

### Breaking Changes

- **Relaxed wrangler spec format: header name/python may now coexist with an inline mamba spec** (`nb_wrangler/spec_validator.py`, `nb_wrangler/hubenv/env_spec.py`): the validator previously rejected `kernel_name`/`python_version` in the `image_spec_header` when a second YAML document (inline mamba spec) was present; that mutual exclusivity is lifted. When both sides define a value, the header wins over the inline spec (hierarchy: CLI > wrangler spec header > inline mamba spec) and the override is logged at INFO. Saved shelf specs now always record the effective `kernel_name`/`python_version` in the header, including inline-form ones, so CLI `--name`/`--python` overrides are captured in the header. Every previously valid spec remains valid; `nbw` consumers (e.g. curation) read the header value first, which equals the effective value hubenv recorded.

### Spec-Save Contract (shared `SpecManager` core)

The designated save path (`SpecManager.save_spec_as`) now pins the contract that
`--reinstall`/`--data-reinstall` rely on — existing hash information and
`date_updated` are preserved unless content actually changes (`docs/spec-format.md`

§ "Spec Save and Integrity Contract"):

- **Copies never propagate an unverifiable hash** (`nb_wrangler/spec_manager.py`): a spec copy (installed-env directory or pantry shelf) whose stored hash verifies under *neither* accepted digest is written with the hash line dropped; when a hash update was explicitly requested (`add_sha256`, e.g. `--spec-update-hash`), the copy's hash is repaired/stamped instead. The *source* spec is still never mutated for cleanliness — an unchanged source save stays a byte-for-byte no-op, stale hash and all. Previously an unverifiable stored hash was copied verbatim into the installed copy, producing false integrity failures on later validation.
- **Spec writes are atomic** (`_write_spec`): every write goes through a temp file in the destination directory plus `os.replace`, preserving existing permission bits; a crash can no longer truncate or delete a spec mid-save.
- **`_content_fp`'s key-order normalization is load-bearing** (`nb_wrangler/spec_manager.py`): the content fingerprint deliberately keeps its pop/re-insert of `date_updated`/`spec_sha256` on the live ruamel structure. That side effect normalizes key order, and every digest ever stamped (including the shipped `sample-specs/` and the legacy 0.9.x goldens) was computed over that normalized order — the canonical digest is key-order-sensitive. Converting it to the "obvious" non-mutating plain-data implementation silently changes digests for any spec whose on-disk key order differs (proved out empirically on `fnc-test-spec.yaml`); do not do it without re-stamping every existing spec.

### Bug Fixes

- **Explicit environment names now control environment and lock operations** (`nb_wrangler/spec_manager.py`, `wrangler_mixin.py`, `compiler.py`): an `image_spec_header.environment_name` override is honored during compilation, reinstall/environment setup, and mamba lock capture instead of being bypassed in favor of `kernel_name`. The compiler also keeps the recorded kernel name separate from the mamba environment `name`, so a root `python3` kernel retains its compiled identity while using the `base` environment and an explicit mission environment name does not overwrite the recorded kernel name. **nbw impact:** explicit environment names now select the intended environment and lock state; **hubenv impact:** the shared naming/compiler changes are inherited, with no new hubenv workflow or spec field. Tests: `tests/test_kernel_env_name.py`, `tests/test_chain_compile.py`, and `tests/test_mamba_lock.py`; full combined suite: **911 passed**.
- **Root-image curation uses isolated runtime prefixes and strict lock validation** (`nb_wrangler/environment.py`, `wrangler.py`, `wrangler_mixin.py`, `compiler.py`, `utils.py`): `root_image` specs now create and use a dedicated target prefix for mamba creation, installation, lock capture, and replay while retaining the published `python3` kernel and `base` environment names. Target existence is checked through `conda-meta`; temporary/curation targets do not register or unregister caller kernels, and runtime paths are not written into specs or locks. Lock capture rejects malformed URLs, wrong-platform entries, duplicate packages, incomplete package coverage, and Python-version mismatches before saving. The spec template now uses the configured `NBW_PYTHON_VERSION` constant. **nbw impact:** root-base curation is isolated and invalid generated locks fail closed; legacy standalone/base-alias behavior remains intact. **hubenv impact:** shared environment/compiler changes are inherited, with no new hubenv workflow or spec field. Tests: `tests/test_root_environment_isolation.py`, `tests/test_mamba_lock.py`, and `tests/test_utils.py`; full combined suite: **924 passed**.
- **Spec-hash stability: one canonical `spec_sha256` algorithm** (`nb_wrangler/spec_manager.py` — new `canonical_spec_sha256()` / `legacy_spec_sha256()`; `nb_wrangler/hubenv/env_spec.py`). The branches historically computed `spec_sha256` over different serializations that could disagree with each other and with stored hashes depending on which dumps had run earlier in the same process (ruamel comment state, absent-vs-blank hash key) — validation could fail on unmodified specs and re-stamped hashes could disagree across runs. There is now a single canonical digest: the spec (including any inline mamba document) converted to plain Python data (JSON round-trip strips all ruamel comment/quote metadata) with `system.spec_sha256` present-and-blank, which `SpecManager.add_sha256()` stamps, `SpecManager.validate_sha256()` / `_stored_hash_is_valid()` check (non-mutating), and hubenv's seed stamping (`env_spec._compute_spec_sha256()`) shares, so the two apps agree by construction in any process history. `validate_sha256()` accepts, for **one release of migration grace**, a stored hash that matches the legacy candidate (the stored file's own text with the hash line blanked); anything else fails with a pointer to `nbw --spec-update` / `hubenv relock` to re-stamp. The shipped `sample-specs/` were re-stamped to the canonical digest (hash line only — every other byte preserved, including the previously-unstable `tike-wrangler-k1.yaml` case). New regression suite: `tests/test_spec_hash_stable.py` (9 tests: dump-history stability incl. two-document and commented specs, absent-vs-blank normalization, non-mutation, shipped-sample validation, stamp→save→reload→validate round-trip, legacy acceptance, rejection, hubenv/nbw parity).
- **Tag-prefix refs now match on a dot boundary and sort numerically during repository cloning** (`nb_wrangler/repository.py`). `resolve_ref_to_sha()` and `resolve_ref_to_entry()` previously filtered candidate tags with `tag.startswith(ref)`, so a spec ref of `2026.2` also matched tags like `2026.25.0`, and they picked the "highest" tag by plain lexicographic sort, so `2026.2.9` beat `2026.2.10`. Both routines now share one selection routine: a ref only matches tags beginning `ref + "."` (e.g. `2026.2` → `2026.2.z` only; never `2026.3.0` or `2026.25.0`) and numeric patch suffixes compare numerically. This makes clone/checkout resolution agree with the `--print-repo-tags` routine, which already behaved this way.
  - The version-prefix selection logic that previously lived only in `NotebookWrangler._select_highest_patch_tag()` moved to `nb_wrangler/utils.py` as `select_highest_patch_tag()` so the print and clone paths share one implementation.
  - Updated tests: `tests/test_tag_prefix_resolution.py` now exercises real resolution routines (dot boundary excludes `2026.3.0`/`2026.25.0`; numeric `2026.2.10` beats `2026.2.9`) instead of hand-replicating the filter.
- **`--docker-list` now reports every matching tag, not just GHCR's first page** (`nb_wrangler/registry.py`). `_list_ghcr_tags()` fetched `ghcr.io/v2/<repo>/tags/list` once and ignored the V2 API's `Link: rel="next"` pagination headers, so tags beyond the first page were silently dropped — `nbw --docker-list <glob>` could miss matches (e.g. a TIKE family straddling a page boundary). It now follows pagination links to completion; the anonymous-token fetch is isolated in a new `_ghcr_pull_token()` helper, and a `"tags": null` page is treated as empty. GHCR's `Link` headers carry **relative** next URLs (e.g. `/v2/<repo>/tags/list?last=...`), so each link is resolved against the response URL (`urllib.parse.urljoin`) before it is requested, and a seen-URL guard stops the walk if the registry ever cycles. The shorthand-tag resolution path (`resolve_image` → `_resolve_tag_from_registry`) shares the fixed listing. **nbw impact:** `--docker-list` output can grow to the full tag set — that is the fix; the output format is unchanged. **hubenv impact:** none — hubenv does not use the registry tag-listing path. Tests: `TestListGhcrTags` in `tests/test_registry.py` (multi-page `Link`-header walk with URL/auth-header assertions; null-tags page). Verification: `make unit-test` 759 passed; `make lint/flake8`, `lint/black`, `lint/mypy`, `lint/radon` clean.

### Documentation

- **Unified migration status and ownership:** the spec-format documentation now
  explicitly marks `common_*` package handling and SPI injection as legacy or
  transitional, and distinguishes permissive schema/development validation from
  the production chain provenance preflight. Chain-aware execution remains
  pending. The target image ownership and build layout are recorded in
  `nb-wrangler-images/docs/image-build-layout.md`. No public API or spec fields
  changed.

### New Features

- **Assets become the full spec-driven copy list (spec 2.7)** (`nb_wrangler/spec_manager.py`, `spec_validator.py`, `injector.py`): every asset entry now declares exactly one *kind* — `repo` (git, the historical form), `uri` (http(s) download with a **mandatory** bare-hex `sha256` content pin; nbw downloads at injection time and verifies the digest before staging, so nothing unpinned enters the build context), or `inline` (literal file content written into the build context, pinned by construction) — and per-entry install metadata `owner`/`group`/`mode`: when declared, the generated `install-assets.sh` applies `chown -R`/`chmod -R` to the destination after the copy (undeclared → no chown/chmod lines at all, preserving historical behavior exactly). Kind exclusivity, source/destination requirements per kind, forbidden field combinations (e.g. `source` on an `inline` entry), octal `mode`, POSIX-or-numeric `owner`/`group`, and non-dict entries are all validated; using a 2.7 kind or metadata field on a spec declaring an older `spec_version` warns. `dev_overrides.assets` is now actually accepted by validation (it previously errored as an unknown override keyword even though the runtime `assets` property honored it) with full-replacement semantics. `WRANGLER_SPEC_VERSION` bumped 2.6 → 2.7. Grouped parents may carry only `repo`/`ref`/`items` — any other parent-level key would be silently dropped by flattening, so it is now a validation error. nbw impact: additive schema + validation + installer-generation; existing `assets`-using specs validate and inject byte-identically. hubenv impact: shared manager/validator; asset fields round-trip untouched (hubenv has no asset workflow). Tests: `tests/test_assets_validation.py` (kinds, exclusivity, pin/mode/owner formats, grouped rules, version gate) and extended `tests/test_assets_injection.py` (ownership/mode emission, no-metadata backward compat, inline staging, uri digest verify + mismatch failure).

- **Mission compiler inputs are isolated from the base and SPI** (`nb_wrangler/compiler.py`): a spec carrying `base` now builds its mamba and pip inputs only from its own environment definition, mission `extra_*` packages, selected notebook requirements, and `TARGET_PACKAGES`. It does not read common/SPI package files or referenced-base specs, compiled outputs, or locks; root-base and legacy standalone package-input behavior remains unchanged; kernel and environment names are now resolved independently. **nbw impact:** chain mission solves no longer implicitly merge base-owned inputs; **hubenv impact:** the shared compiler change is inherited, but hubenv gains no new chain workflow or spec field. Tests: `tests/test_chain_compile.py`.

- **Chained specs: digest-pinned root images and `base:` inheritance (spec 2.6)** (`nb_wrangler/constants.py`, `spec_manager.py`, `spec_validator.py`): wrangler specs can now chain. A **root (base) spec** declares its ultimate build input inline via a new top-level `root_image:` section — a generic OS server image (e.g. `debian:13`) pinned by content digest, optionally plus the digest-pinned `micromamba` solver stage — so the base platform image is itself built by wrangler from a wrangler spec and is structurally identical to mission images (root script, apt packages, conda environment, pip packages, roughly in that sequence). A **base-derived (mission) spec** declares a new top-level `base:` section pointing at the base: `base.image` (`name` + `sha256:` digest) is the *authoritative* pinned image instance the mission image is built `FROM`, while `base.spec` (`repo` + `path`, optional `ref`/`spec_sha256`) records how that base image was generated for regeneration and audit. The two sections are mutually exclusive; digests must match `sha256:<64 hex>`; specs carrying either section are exempt from the `repositories` required-key check (base images curate no notebooks); using either section on a spec declaring `spec_version` < 2.6 warns. `WRANGLER_SPEC_VERSION` bumped 2.5 → 2.6. The initial chain schema is permissive for development; the production provenance preflight is described below. Injection and curation workflow consumption and FROM-digest wiring remain pending; `--inject-spi` behavior is byte-identical for existing specs. nbw impact: additive schema additions to the shared `SpecManager.ALLOWED_KEYWORDS` allow-list plus new read-only properties (`root_image`, `base`, `base_image_ref`). hubenv impact: shares the same validator/manager; chain fields simply round-trip untouched through hubenv flows. Tests: `tests/test_chain_specs.py` (valid root/mission specs without repositories, digest and bare-hash format enforcement, mutual exclusivity, unknown-keyword rejection, version-gate warning, manager property round-trips); demo specs `sample-specs/base-spec-demo.yaml` and `sample-specs/mission-on-base-demo.yaml`.

- **Production chain provenance preflight** (`nb_wrangler/spec_manager.py`, `spec_validator.py`, `wrangler.py`, `registry.py`): production chain actions now validate immutable base-spec refs and canonical hashes, load a clean exact-commit base checkout, verify the referenced root inputs and authoritative image digest, reject copied base environment/lock definitions, and reject floating VCS inputs before environment setup or workflow mutations. Schema-only `--spec-validate`, development overrides, legacy standalone specs, and the explicit `--spec-update-hash` repair path retain their behavior. **nbw impact:** invalid production chain provenance now aborts before mutations; **hubenv impact:** the shared manager/validator changes are inherited, but hubenv gains no new chain workflow or public API. Tests: `tests/test_chain_specs.py` and `tests/test_registry.py`; full combined suite: **890 passed**.

- **Per-repository contribution ignores (`ignore: [notebooks, code, data]`)** (`nb_wrangler/constants.py`, `spec_manager.py`, `spec_validator.py`, `data_wrangler.py`): each `repositories.<name>` entry may now carry an optional `ignore` list naming the contribution classes that repository must *not* provide. `notebooks` suppresses that repo's notebooks (and therefore their extracted imports), `code` suppresses `requirements.txt` discovery under its selections, and `data` suppresses collection of its root `refdata_dependencies.yaml`. Classes not listed are still collected, so a repo can contribute only data, only packages, etc.; the repo is always cloned (v1). An absent or empty `ignore` preserves pre-2.4 behavior for every existing spec. `WRANGLER_SPEC_VERSION` bumped 2.3 → 2.4; the field round-trips into `out.repositories` for locked-mode replay and is overridable via `dev_overrides.repositories.<name>.ignore`. Tests: `tests/test_contribution_ignore.py` plus ignore validation coverage in `tests/test_spec_validator.py`.

- **`--spec-legacy-sha256` — mode-selectable spec stamping** (`nb_wrangler/cli.py`, `config.py`, `spec_manager.py`, `hubenv/env_spec.py`): canonical-digest specs were unreadable by 0.9.x nbw (mixed-line pipelines: curate on a 0.10 box, `--reinstall` on a 0.9.5 image build). Validation now accepts **both** digests permanently (canonical, or the legacy file-derived one); the flag selects which digest future stamps produce: `add_sha256()` stamps the byte-exact 0.9.x digest under the flag, and `hubenv` seed stamping (`_compute_spec_sha256`) honors the same config field. A hash in the *other* mode counts as "stale" for `add_sha256` saves, so `nbw --spec-legacy-sha256 --spec-update` (or plain `--spec-update`) converts a spec between digests; content-unchanged saves with a mode-matching hash stay byte-for-byte no-ops. Tests: `tests/test_legacy_hash_mode.py` (11 tests; legacy goldens computed with the real 0.9.5 `SpecManager`, single-doc and two-document specs, dual acceptance in both directions, conversion round-trips, no-op contract, hubenv parity, CLI wiring).

- **Locked (explicit) mamba environments via `--env-lock`** (`nb_wrangler/cli.py`, `config.py`, `environment.py`, `wrangler.py`, `spec_manager.py`, `utils.py`): the mamba layer was until now *unlocked by design* — `out.mamba_spec` carries loose solver constraints (`python=3.13`, `setuptools<82.0.0`) and every install re-resolves them, so the conda tree drifts between machines and dates while only the pip layer is truly pinned. With `--env-lock` (off by default), curation captures `mamba list --explicit` after the environment is created and *before* pip packages install, recording it in `out.mamba_locks` — a **list** of lock entries, one per platform, each with `platform` (the curating machine's conda subdir, e.g. `linux-64`, `osx-arm64`), `locked` (capture date), and `packages` with **one package URL per list element** for readable, line-per-package diffs. Reinstalling finds the entry for the current machine's subdir, converts `packages` back into `@EXPLICIT` file form, and replays it verbatim: no solving, per-package content hashes. Because micromamba can only solve for the machine it runs on, locks are per-platform — each platform needs one locking-curation run there once; a spec with no entry for the current subdir warns loudly and falls back to the loose re-solve. `--dev` always ignores recorded locks. Unlocking is active, not passive: an unlocked `--curate` on a spec that *does* carry a lock for the architecture being curated **retires that platform's entry** (so a frozen, different tree can never outrank the loose tree the curator just resolved and tested), keeping other platforms' locks; with no lock for this platform the step is a true no-op (no capture, no pointless save). Base environments are explicitly not lockable (a base is never wrangler-created; merging a frozen tree into a platform-owned base is the fragile case we avoid) and those specs keep loose-merge behavior with a warning. `WRANGLER_SPEC_VERSION` bumped 2.4 → 2.5; `mamba_locks` is additive, so every pre-lock spec still validates and curation/reinstall behavior with the flag absent is unchanged. New helpers: `utils.platform_subdir()` (host → subdir map), `EnvironmentManager.parse_explicit_lock()` / `render_explicit_lock()` (the @EXPLICIT text ↔ per-package-list round trip), `EnvironmentManager.capture_mamba_lock()` / `create_environment_from_lock()` / `lock_file_path()`, and the list-level helpers in `wrangler.py` (`lock_for_platform`, `lock_entry_replaced`, `lock_entry_retired`, `locked_platforms`). Tests: `tests/test_mamba_lock.py` (capture/replay against a faked mamba, per-platform fallback, dev ignores locks, base refusal, merge-and-resave, spec round-trip).

- **Production mamba reinstall/build fails closed on invalid or missing locks** (`nb_wrangler/wrangler.py`, `environment.py`, `cli.py`, `utils.py`): production reinstall/build now requires a non-empty, well-formed `out.mamba_locks` entry for the active conda platform, rejects duplicate platforms/packages and locks that do not cover `out.mamba_spec` conda dependencies, and replays the entry without a loose solve. Existing environments are verified against the recorded lock before being skipped. Base environments can be locked independently of mission environments. Development and unlocked curation retain their transitional loose behavior. **nbw impact:** production specs without the required lock now stop before environment setup or image-build mutations; **hubenv impact:** the shared environment/wrangler changes are inherited, but hubenv gains no new chain workflow or spec field. Tests: `tests/test_mamba_lock.py` and `tests/test_reinstall_versions.py`.

---

**v0.9.5** change notes (since v0.9.4):

### New Features

- **`--quiet-downloads` flag for CI pipelines** (`nb_wrangler/cli.py`, `nb_wrangler/config.py`, `nb_wrangler/pantry.py`, `nb_wrangler/utils.py`). When passed, nb-wrangler's data downloads run with reduced wget output: wget's captured output is discarded on success, and on a failed download the output is printed to **stderr** along with the `DataDownloadError` (and included in the error message), so CI pipelines stay quiet on success yet remain debuggable after failures. Behavior without the flag is unchanged — wget output still goes directly to the terminal as before.
  - `robust_get()` gains a `reduced_output` parameter (`nb_wrangler/utils.py`); new helpers `_exc_output()` and `_report_wget_failure()` isolate the timeout/failure reporting paths, both of which surface captured output.
  - `WranglerConfig` gains the `quiet_downloads` field (`nb_wrangler/config.py`); `NbwShelf._quiet_downloads()` reads it and passes it through `NbwShelf.download_data()` (`nb_wrangler/pantry.py`).
  - New tests: `tests/test_quiet_downloads.py`, plus `quiet_downloads` coverage in `tests/test_config.py` and the `reduced_output` failure-path tests in `tests/test_utils.py`.

### Not included in this release (reverted on this line)

- **The "spec-update protocol consolidation" (commit `62ce658`) was reverted from the `0.9.x` line before cutting this release**, deliberately, so that this stable line and the `hubenv` development line (`plan-b-rebased`) can be consolidated without semantic conflict (see `docs/combine-branches.md` for the decision record). Concretely, 0.9.5 does **not** ship:
  - the `--reinstall`/`--data-reinstall` non-mutation fix for wrangler specs,
  - the `SpecManager.update_and_save()` designated save path,
  - the non-mutating `validate_sha256()` (deep-copy hash routine), or
  - the `SpiInjector.inject()` failure-on-archive-save hardening.
  - **The goals of that work are still met in the next release line (0.10.0)**, which achieves `--reinstall`/`--data-reinstall` non-mutation through content-aware spec saving (a save to an unchanged source spec is a byte-for-byte no-op). The held-back acceptance suite (`tests/test_readonly_specs.py`, 12 tests) and `docs/plans/readonly-specs-plan.md` are retained as the gate for re-implementing the remaining pieces on `main` after the branch consolidation.
- **v0.9.4** (tag `v0.9.4` / commit `dabd577`) was a version-bump-only release and therefore has no section of its own; this section covers everything since v0.9.3 that is not already noted above.

### Verification

- `make unit-test`: 298 passed (0.9.4 line was 310; the 12-test `tests/test_readonly_specs.py` suite was removed with the revert above).
- `make lint/black`, `make lint/flake8`, `make lint/radon`, `make lint/mypy`: clean.

---

**v0.9.3** change notes (since v0.9.2):

### Bug Fixes

- **`--packages-omit-spi` flag now effective** (`nb_wrangler/compiler.py`). The `packages_omit_spi` config flag was checked but had no effect during requirements compilation — SPI pip files were still included in the gathered `spi_pip_files` list. The flag is now respected: when `self.config.packages_omit_spi` is set, `spi_pip_files` is an empty list, skipping inclusion of SPI pip requirements.

### Micromamba Environment Isolation Fixes

- **`wrangler_run` now injects `MAMBA_ROOT_PREFIX`** (`nb_wrangler/environment.py`). When a system-level micromamba is installed, shell init scripts set `MAMBA_ROOT_PREFIX` (and `MAMBA_EXE`) to the system installation. Without an explicit override, subprocess calls could find the wrong `micromamba` binary or look for environments in the wrong directory, leading to PEP 668 errors from system Python. `wrangler_run` now always sets `MAMBA_ROOT_PREFIX` to nb-wrangler's own `NBW_MM` directory in the subprocess environment.
- **Removed `MAMBA_ROOT_PREFIX` / `CONDA_ROOT_PREFIX` fallbacks from `NBW_ROOT` and `NBW_MM`** (`nb_wrangler/constants.py`). These fallbacks caused nb-wrangler to adopt a system-level micromamba's root prefix as its own installation directory, causing environment lookups to fail. `NBW_ROOT` and `NBW_MM` now default strictly to `~/.nbw-live` and `~/.nbw-live/mm` respectively.

- **`--quiet`/`-q` now suppresses startup version log** (`nb_wrangler/cli.py`). The `WranglerLogger` is now constructed with `quiet=args.quiet`, so the `Wrangler version:` INFO message is suppressed when `--quiet` is passed. Previously, version output was guarded by an `if not args.quiet` check that bypassed the logger's own quiet mode.
- **`--env-print-name --quiet` suppresses all output except environment name** (`nb_wrangler/cli.py`). Specifying no spec results in no output but exit status 1.

### Timeout Constants

- **New `PULL_TIMEOUT` constant** (`nb_wrangler/constants.py`). Docker `pull` operations now use a dedicated 1-hour (3600s) timeout (`PULL_TIMEOUT` in `constants.py`, imported into `registry.py`), instead of the generic `DEFAULT_TIMEOUT`.
- **Increased `DEFAULT_TIMEOUT`** from 300s to 600s.

### Tests Added

- `tests/test_environment.py` — `TestWranglerRunMambaRootPrefix` test class verifying that `wrangler_run` injects `MAMBA_ROOT_PREFIX` into the subprocess environment and respects explicitly provided `env` dicts.
- `tests/test_logger.py` — `test_quiet_suppresses_stderr`, `test_quiet_does_not_suppress_stdout`, and `test_non_quiet_outputs_to_stderr` tests for the `quiet` parameter on `WranglerLogger`.

---

**v0.9.2** change notes (since v0.9.1):

### Bug Fixes

- **Fixed `--packages-ignore-versions` path bug** (`nb_wrangler/compiler.py`). `_strip_versions_from_requirements` previously embedded the *full filesystem path* of each requirements file into the stripped output filename (e.g. `stripped_/home/.../aperture_photometry/requirements.txt_abc123.txt`). Path separators were interpreted as directory separators, so the stripped file was written to a nested path that never matched what the compiler subsequently looked for, causing a `FileNotFoundError`. The filename now uses only `Path(req_file).name`, keeping stripped files flat in the output directory while the sha256 hash continues to disambiguate duplicate basenames.

### Behavior Changes

- **`--print-repo-tags` now resolves tags against the live remote** (`nb_wrangler/wrangler.py`).
  _Provenance note: this rework was previously listed under v0.9.0, but per git history (commits `fdc3011`, `fb76b8b`) it first landed after the `v0.9.1` tag; the note was moved here for accuracy against the actual released code._
  - Uses `git ls-remote --tags <url>` (no clone required) to enumerate tags for each repo URL.
  - Version-prefix refs (e.g. `2026.2`) are resolved to the highest `x.y.z` tag with the greatest numeric `z`.
  - Non-version refs (e.g. `main`) are returned as-is when no matching tags are found.

---

**v0.9.1** change notes (since v0.9.0):

### Version & Logging

- **Unconditional version output** in wrangler log messages (`nb_wrangler/cli.py`). The wrangler now logs `Wrangler version:` at startup for every run, distinct from `--version` (which prints solely the version string and exits). This makes version identification easier when reviewing log output.
- **Migration Overview** comment added to the top of `docs/CHANGES.md`, documenting the ongoing factoring of production specs and image building out to the sister repository at [spacetelescope/nb-wrangler-images](https://github.com/spacetelescope/nb-wrangler-images.git); images are under [nb-wrangler-images public GHCR](https://github.com/spacetelescope/nb-wrangler-images/pkgs/container/nb-wrangler-images)).

### `--reinstall` Workflow

- **Dropped repo cloning from `--reinstall`**. The reinstall workflow no longer invokes `_prepare_all_repositories_locked`; since a prior `--curate` run already wrote resolved repository SHAs, notebook paths, and imports into the spec output, repos are not re-cloned during reinstall.

---

**v0.9.0** change notes:

### Migration Overview

`nb-wrangler` is in the process of factoring production specs and image building out to a sister repository `nb-wrangler-images` which is coming online *now* but with straggling  clean-up work to do removing dead functionality and documentation from `nb-wrangler` and updating it as needed at `nb-wrangler-images.`  Going forward all production specs will be CM'ed on GitHub's [spacetelescope/nb-wrangler-images](https://github.com/spacetelescope/nb-wrangler-images.git) and images will now be located under spacetelescopes [nb-wrangler-images public GHCR](https://github.com/spacetelescope/nb-wrangler-images/pkgs/container/nb-wrangler-images).

### New Features

- **Assets Injection** (`nb_wrangler/injector.py` + 207 lines, `tests/test_assets_injection.py`)
  - New `assets:` spec section bundles static files from git repos into Docker images during SPI injection/curation.
  - Supports flat syntax (single item) and grouped syntax (`items:` sub-list sharing common repo/ref).
  - `contents_only` flag copies directory contents rather than the directory itself.
  - Source paths support trailing `/` notation for contents-only mode plus glob patterns.
  - Generates `install-assets.sh` script in the environments directory.

- **System Commands Override** (`system.commands.{mamba, pip, favor}`)
  - New spec-level `system.commands: { mamba: ..., pip: ..., favor: ... }` section overrides Mamba/pip executables.
  - `favor` controls precedence when both env vars and spec define values: `spec` (default) or `environment`.
  - CLI flags (`--mamba-cmd`, `--pip-cmd`) always override both spec and env vars.

- **NBW_OVERRIDES_MODE** Environment Variable
  - Set to `--dev` or `--prod` to change default override behavior for all workflows (default is `--prod`).
  - Replaces earlier reliance on implicit heuristic detection of dev/prod mode.

- **Calver Tag Resolution** (repository checkout)
  - Automatic resolution of abstract tags (branch prefixes like `2026.2`) by listing git tags, sorting descending, and picking the highest matching prefix.
  - Falls back to partial SHA when full tag resolution fails.

- **YAML Type Normalization** (`nb_wrangler/yaml_typed_values.py`)
  - New module normalizes YAML values (dates, numbers, booleans) to strings via `yaml_typed_values.normalize_value()`, preventing type mismatches downstream.

- **Environment Variables in Spec** (`environment_vars`, `test_environment_vars`)
  - New top-level `environment_vars:` spec section, like variables in `refdata_dependencies.yaml` but specified directly in the wrangler spec; merged into refdata during data collection.
  - New `test_environment_vars:` spec section injects test-scoped env vars via `_inject_test_env_vars()` before notebook/import tests run.

- **`--print-repo-tags` flag** added to print one `url ref` line per spec repository. As of this release it printed the spec's `ref`/`resolved_ref` without querying remotes; the `git ls-remote --tags` rework shipped in **v0.9.2** (see those notes).

### Spec & Validation

- **Spec Validation & Version Awareness**
  - Added warning when a spec's `system.spec_version` is greater than `WRANGLER_SPEC_VERSION`, signaling that the wrangler version may not recognize all features in the newer spec format — a prompt to upgrade nb-wrangler. A deprecation warning (existing behavior) still fires for older versions. Current supported version: `2.3`.
  - Added `_validate_dev_overrides_section()` allow-list validation: enforces that keywords under `dev_overrides` and `deactivated_dev_overrides` mirror the top-level spec schema, catching typos/unsupported keys early. Reuses `_check_allowed_keywords()` for recursive checking against `ALLOWED_KEYWORDS`.

- **Package-List Dev Overrides (full-replacement semantics)**
  - Added `extra_mamba_packages`, `common_mamba_packages`, `extra_pip_packages`, `common_pip_packages`, and `apt_packages` to the `_OVERRIDES_SCHEMA` whitelist. When present under `dev_overrides` in `--dev` mode, these lists **replace** (rather than append to) their top-level counterparts via the new `_overridden_list()` helper on `SpecManager`. In `--prod` mode overrides are never consulted. An empty override list clears the base entirely.

### Refactoring & API Changes

- **Selector-Based Path Data Structures**: `collect_notebook_paths()`, `NotebookImportProcessor.extract_imports()`, and `NotebookTester.filter_notebooks()` now use `list[dict[str, list[str]]]` format (selector_name → [paths]) instead of flat dictionaries.
  - `SpecManager.collect_notebook_paths()` signature changed: removed `repos_dir` parameter; now reads `self.config.repos_dir` internally.
  - `NotebookImportProcessor.extract_imports()` signature changed: takes `notebook_paths: list[dict[str, list[str]]]` (selector→files format); returns only `dict[str, list[str]]` (removed the `list[str]` unique imports return value).
  - `NotebookTester.filter_notebooks()` signature changed: takes `notebook_configs: list[dict[str, list[str]]]` (selector→files format).

- **Requirements.txt Discovery** (`SpecManager.get_requirements_files()`, new)
  - `requirements.txt` files are now discovered via `get_requirements_files()` (globbing configured `selected_notebooks` selections) under `self.config.repos_dir/<repo_name>`, not from `collect_notebook_paths()` results. Fixes discovery of orphan `requirements.txt` files in package-only directories (no notebooks). Returns `list[dict[str, list[str]]]`.
  - `SpecManager.flatten_req_data()` / `flatten_req_files()` (new methods) flatten the selector→files mapping into a flat list or dict.
  - Orphan handling: `_match_paths` logs "(orphan)" for `.txt` files whose parent directory has no `.ipynb` files.

- **Consolidate Environment Split**
  - `RequirementsCompiler.consolidate_environment()` no longer takes `notebook_paths` and no longer returns `non_mamba_pip_req_list` (now a 3-tuple instead of 4-tuple). The pip-file-gathering portion previously inside `consolidate_environment` is now handled by the new `RequirementsCompiler.consolidate_packages()` method, which calls `spec_manager.get_requirements_files()`.

### Configuration & CLI

- **`NBW_REPOS_DIR` support**: Repository directory default now configurable via `NBW_REPOS_DIR` env var (defaults to `references`).
- **`--quiet`/`-q` flag**: Suppresses all log output to stderr (stdout still visible for `--spec-name`, `--docker-list`, etc.).
- **Renamed**: `--finalize-dev-overrides` → `--spec-disable-dev-overrides`.
- **`--test-isolate-notebook` flag** (`config.py`, `environment.py`): Controls whether notebook tests run in an isolated temp copy or in-place (default is now in-place).
- **`--data-clean-symlinks` flag** (`cli.py`, `config.py`, `wrangler.py`): Controls cleanup of symlinks from spec locations to pantry installations; relies on `--data-env-vars-mode` to distinguish pantry vs spec modes. Environment variables track the selected notebook kernel/active environment within notebooks and terminal sessions.

### Behavior Changes

- **Default Image Registry**: Changed from generic to `spacetelescope/nb-wrangler-images`.
- **Default Environment Variables Mode**: Switched from `spec` to `pantry` (no longer creates refdata symlinks).
- **Default Notebook Testing**: Now in-place; replaced `test_directory_setup()` on-demand temporary tree copy with a conditional: isolated only when `--test-isolate-notebook` is set, otherwise uses the notebook's parent directory as `test_dir`.
- **`copy_shared_modules` Idempotency** (`utils.py`): Skips copying if the file or a like-named symlink already exists in the destination.
- **Registry Environment Variables** (`constants.py`): Reads `NBW_IMAGE_REGISTRY` and `NBW_IMAGE_PROJECT` env vars before applying default registry/project values.

### Infrastructure & Tooling

- **Timeout Increases** (all constants doubled or more):
  - `REPO_CLONE_TIMEOUT`: 300 → 7200
  - `INSTALL_PACKAGES_TIMEOUT`: 1800 → 3600
  - `PIP_COMPILE_TIMEOUT`: 600 → 1200
  - `IMPORT_TEST_TIMEOUT`: 60 → 120
  - `ARCHIVE_TIMEOUT`: 1200 → 3600
- **Bootstrap Script Fixes**: Commented out micromamba self-update (was hanging functional tests); added `set +x` to prevent debug output pollution; updated for `NBW_MAMBA_DEFAULT` vs `NBW_MAMBA_CMD` refactoring.
- **Pantry Read-Only Safety** (`tests/test_readonly_pantry.py`): Pantry on-demand directory creation avoids crashes when users/post-start-hook try to modify read-only pantries.
- **Dockerfile-aux.sh Auto-Cleanup** (`injector.py`): Added auto-code to `dockerfile-aux.sh` to remove itself after execution completes.
- **Asset/Symlink Cleanup Post-Install** (`injector.py`): Appends cleanup commands to end of `install-assets.sh`: removes the `/opt/environments/assets` staging directory and `install-assets.sh` itself after execution. Also simplified generated `install-assets.sh` code (removed unnecessary if/else branching; distinguished directory vs file destinations via `destination.endswith('/')` instead of runtime `os.path.isdir`).
- **Papermill Path Fix** (`notebook_tester.py`): Changed papermill invocation to pass the full notebook path instead of `os.path.basename()` only.
- **`resolve_var` Typo Fix** (`utils.py`): Corrected function name from `resolve_var` to `resolve_vars`.
- **`input()` Bug Fixes** (`notebook_tester.py`, `wrangler.py`): Fixed bugs in notebook location prompting and `input()` calls that crashed in non-tty contexts.
- **Notebook Progress Counter** (`notebook_tester.py`): Displays "X/Y notebooks" progress during notebook tester runs.
- **Bugfix: `override_pip_packages` Undefined Handling** (`compiler.py`): Fixes erroneous build-arg string when `override_pip_packages` is undefined.
- **Environment & Reset Curation Fix**: Fixed issue with deleting environments during `--reset-curation`; environment teardown now handles edge cases more gracefully (additional tests added to `test_environment.py`).

### Sample Specs & Tests

- **Sample Spec Updates**: Updated `sample-specs/RomanNexus-2026.2.yaml` to illustrate latest spec format (version 2.3) extensions, including new package-list override support and cleaned `dev_overrides` sections. Added baseline 2026.2 Roman spec for tagging dev. Added `specs/roman/astroquery-mast-test.yaml` and `specs/jwebbinar/jwebbinar-50.yaml`.

- **Tests Added (13 new/updated files)**:
  - `tests/test_assets_injection.py` — asset injection tests
  - `tests/test_config.py` (180 lines) — config parsing tests
  - `tests/test_constants.py` (148 lines) — constants validation tests
  - `tests/test_environment.py` — environment setup and teardown tests
  - `tests/test_logger.py` (108 lines) — logger tests
  - `tests/test_readonly_pantry.py` — read-only pantry safety tests
  - `tests/test_registry.py` — registry function tests
  - `tests/test_spec_manager_extended.py` (318 lines) — spec manager extended tests
  - `tests/test_spec_validator.py` (367 lines) — spec validator tests, including `TestPackageListDevOverrides` and `TestDevOverrideValidation`
  - `tests/test_tag_prefix_resolution.py` — calver tag resolution tests
  - `tests/test_utils.py` (368 lines) — utility function tests
  - `tests/test_yaml_typed_values.py` (82 lines) — YAML typed value normalization tests

---

**v0.8.1 Change Notes** (62 commits, ~5.9k lines added, ~1.4k lines deleted)

**Core Framework**
- Workflow resilience: `run_workflow()` now supports a `continue_on_failure` flag, allowing curation and data-reset workflows to complete remaining steps and report warnings instead of failing hard on individual step errors
- Re-enabled `self._env_compact` in the data-reset curation workflow pipeline (was commented out)

**Spec Handling & Data Manager**
- Refdata spec parsing now validates allowed keys (`install_files`, `other_variables`) and raises clear errors for unknown keywords
- `DataSection.data_path` handles None values gracefully (defaults to empty string)
- Moved spec file `nbw-wrangler-spec.yaml` from repo root into `specs/roman/nbw-wrangler-spec.yaml`

**URI Resolution (`utils.py`)**
- Rewrote `uri_to_local_path()` with proper scheme detection using `urllib.parse.urlparse()` instead of string prefix checks
- Improved `file://` URI and local path handling with FileNotFoundError for missing files
- Better error messages for unsupported URI schemes

**Compiler Changes**
- `extra_pip_packages.txt` and `common_pip_packages.txt` now written to the output directory via `utils.writelines()` instead of the current working directory (uses `tempfile` internally)
- Cleanup of pip packages files also respects `config.output_dir` path

**CLI Flags**
- Re-added `--env-compact` flag (was removed in a prior version)
- `--reset-curation` and `--data-reset-curation` now issue warnings for each failed step, making cleanup of incomplete curations more resilient

**Version & Dependencies**
- Version bump to 0.8.1
- Restored pandas version constraint to latest `3.x.y`
- Deactivated dev overrides for jwebbinar spec

**Specs**
- Renamed jwebbinar spec from `jwebbinar.yaml` to `jwebbinar-49.yaml`
- Created inline data and notebooks path in the updated jwebbinar-49 spec with embedded `refdata_dependencies`
- Established baseline "classic" image build specs for Jwebbinar and TIKE (targeting migration to wrangler generic builds)
- Removed `RomanNexus-2026.1.yml` spec from jwebbinar directory

**GitHub Actions / CI**
- Updated `.github/workflows/curate.yml` workflow
- Minor updates to `reinstall.yml`, `trigger-curate.yml.disabled`, and `trigger-remote-curate.yml.draft`

# 0.8.0 02-03-2026 Enhanced Testing and Environment Management

- Added regex support to `--test-notebooks` (and by extension `-t`, `--test-all`, `--test-imports`) allowing users to specify a subset of notebooks for testing.
- Added `--env-kernel-cleanup` command to scan and remove "dead" Jupyter kernels from the user's registry.

# 0.7.0  01-28-2026  RGES-Nexus wrangler image


# 0.6.0  12-18-2025  Roman-20 classic image build with data support


# 0.5.0  10-24-2025  Data and Shared Data Handing

- Added workflows and steps for collecting and curating data from notebook repos
- Validates refdata_dependencies.yaml files scraped from notebook repos.
- Collects data urls, sizes, archive hashes, env var definitions
- New CLI steps:
    - --data-collect
    - --data-download
    - --data-update
    - --data-validate
    - --data-unpack
    - --data-pack
    - --data-delete (both, archived, unpacked, "")
    - --data-select <regex> on (notebook repo, repo section, or archive URL)

    - --data-curate     (spec definition workflow)
    - --data-reinstall  (target system data installation)

- Downloads data and captures meta-data to spec
- Validates local re-installs using sha256 and archive length
- Packs / Unpacks data / Updates internal metadata for changes
- Populates environments with data env vars pointing to unpacked data

# 0.4.0  10-01-2025  Re-install and submit-for-build workflows

- Added `--submit-for-build` workflow for pushing wrangler spec to GitHub to trigger build.  This
  is v1.0 of the true wrangler image build paradigm and results in automatic image builds by GitHub Actions.
  This is in prototype-only mode and requires curator setup on github to enable submissions.

- Added `--inject-spi` workflow for dropping wrangler-defined requirements back into the standard
  locations in science-platform-images original deployments.  This updates the local science-platform-images
  clone in a way similar to that which a platform developer did during the original SPI build process,
  nominally hand-copying package and notebook requirements into the SPI codebase, then building and PR'ing
  those.  This is just a minimal short-cut and time-saver relative to classic builds under the assumption that the
  wrangler has already been used to define the requirements. Anything outside the scope of requirements-drop-in,
  including the image build and deployment itself, nominally still need to be handled with unchanged
  original processes.  This may include additional work such as updating the post-start-hook appropriately.

# 0.2.0  07-20-2025  Baseline nb-wrangler Python project with injection

- Re-packaged prototype as spacetelescope/nb-wrangler Python project using pyproject.toml
- Re-partitioned and re-wrote prototype as full fledged multi-module package
- Standardized isolated environment management around:
-- micromamba (small fast standalone little brother of mamba for native environment)
-- uv (Modern / pip package manager implemented in Rust for speed)
- Added dedicated nbwrangler (runs tool) and spec'ed (notebook target) environments
- Added simple "nb-wrangler bootstrap" process requiring bash, curl, and git.
- Simplified usage with idempotent "automatic cloning" and "automatic target environment creation"
-- Automatically adds requirements for nb-wrangler to target environment
- Added one-stop --curate switch for --compile --install --test for notebook environment iteration
- Added "SPI injection" to populate the spec'ed science platform images deployment with wrangler outputs
-- Implictly includes extra micromamba/mamba and pip requirements imposed by SPI
- Directly integrated code implementing import testing and notebook testing

# 0.1.0  07-01-2025 Monolithic prototype for demo

- Used to define and implement initial YAML spec inputs and outputs
- Demo'ed basic functionality of environment compilation, installation, and testing
