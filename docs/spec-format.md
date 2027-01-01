# Wrangler Spec Format

You can generate a basic default wrangler spec template using the `--spec-init` command:

```bash
nbw --spec-init my-spec.yaml
```

## Example Spec

Below is a prototype wrangler spec for TIKE in the new format:

```yaml
# Image header information
image_spec_header:
  image_name: TIKE 2025.07-beta
  deployment_name: tike
  kernel_name: tess
  display_name: TESS
  description: |
    This is a beta test of the latest TIKE packages. Use at your own risk!
  valid_on: 2025-07-02
  expires_on: 2025-10-02
  python_version: 3.11.13

# Repositories where notebooks are located
repositories:
  tike_content:
    url: https://github.com/spacetelescope/tike_content
    ref: main
  mast_notebooks:
    url: https://github.com/spacetelescope/mast_notebooks
    ref: main

# Named blocks for selecting notebooks
selected_notebooks:
  tike_lcviz:
    repo: tike_content
    root_directory: content/notebooks/lcviz-tutorial/
    include_subdirs: [ "." ]
    tests:
      papermill: false # This notebook is known to fail papermill tests
  tike_data_access:
    repo: tike_content
    root_directory: content/notebooks/data-access/
    include_subdirs: [ "." ]
  mast_kepler:
    repo: mast_notebooks
    root_directory: notebooks/Kepler
    include_subdirs:
      - identifying_transiting_planet_signals
      - instrumental_noise_4_electronic_noise

extra_mamba_packages:
  - pip
common_mamba_packages:
  - hdf5
extra_pip_packages:
  - boto3
common_pip_packages:
  - requests

apt_packages:
  - curl
  - vim

dockerfile_aux_sh: |
  # Install some extra stuff
  echo "Installing extra stuff..."
  apt-get update && apt-get install -y some-extra-pkg

system:
  spec_version: 2.3
  archive_format: .tar
  primary_repo: tike_content
  nb-wrangler:
    repo: https://github.com/spacetelescope/nb-wrangler.git
    ref: main
  spi:
    repo: https://github.com/spacetelescope/science-platform-images.git
    ref: main
```

## Sections of the Wrangler Spec

### **image_spec_header**
This section provides metadata about the image and Python environment.
   - **image_name**: A name for your image (e.g., `TIKE 2025.07-beta`).
   - **deployment_name**: The deployment name, which can be `tike`, `roman`, `jwebbinar`, or `wrangler`.
   - **kernel_name**: The kernel name, currently `tess`, `roman-cal`, or `masterclass` for SPI injection,  anything for wrangler.
   - **display_name**: The name as it will appear in the JupyterLab kernel selection list (e.g., `TESS`).
   - **description**: A brief description of the image and its purpose.
   - **valid_on** and **expires_on**: Dates specifying when the image becomes valid and when it expires, respectively.
   - **python_version**: The version of Python supported by the image (e.g., `3.11.13`). This is used for simple definition environments. It may also coexist with an inline mamba spec, in which case it takes precedence over the inline spec's `python=` pin (see [Two Environment-Definition Forms](#two-environment-definition-forms)).

## Two Environment-Definition Forms

A wrangler spec defines the kernel environment in exactly **one** of two
forms (single-document "simple", or two-document "inline"). The two
environment-definition methods (`python_version` in the header and an inline
mamba spec) may now **coexist** in the inline form: when they disagree, the
header wins over the inline mamba spec.  The external `environment_spec` form
remains mutually exclusive with both.

| Form | Documents | `image_spec_header` |
|------|-----------|---------------------|
| **Simple** | single YAML document | **requires** `kernel_name` **and** `python_version` |
| **Inline** | two YAML documents (separated by `---`) | may also contain `kernel_name`/`python_version`; when present, they take precedence over the second document's `name`/python pin |

In the **inline** form the second YAML document is a bare mamba spec that must have a `name`:

```yaml
# ---- first document (header + lists) ----
image_spec_header:
  image_name: hubenv-env
  display_name: HubEnv
  deployment_name: wrangler
  valid_on: 1970-01-01
  expires_on: 2099-12-31
extra_mamba_packages:
  - scipy
extra_pip_packages:
  - pandas
environment_vars:
  MY_VAR: "hello"
---
# ---- second document (inline mamba spec) ----
name: hubenv-env
channels:
  - conda-forge
dependencies:
  - python=3.12
  - numpy
  - pip
  - pip:
      - requests
```

The inline mamba spec is mamba-clean: it carries the environment's `name`, `channels`, and `dependencies` (including its `python=…` dependency), but **not** `environment_vars` — environment variables live in the first document's top-level `environment_vars`. When a second YAML document is present, the header may still carry `kernel_name`/`python_version`; they are now permitted, and when both the header and the second document define a value, the header wins (the second document's `name`/`python=…` pin is used only when the header does not define one). Name/python resolution follows the hierarchy CLI > wrangler spec header > inline mamba spec, and the inline validator (`_validate_inline_spec`) only requires the second document to be a dictionary with a `name`.

### **repositories**
This section defines a dictionary of the git repositories that contain notebooks. Each repository is given a short, memorable name that will be used to refer to it in the `selected_notebooks` section.

Each entry in `repositories` has the following fields:
- **url**: The URL of the git repository.
- **ref**: The git branch, tag, or commit hash to use (defaults to `main`).
- **ignore**: (Optional, since spec 2.4) A list of *contribution classes* this
  repository must **not** contribute. Allowed entries: `notebooks`, `code`, `data`.
  An absent or empty `ignore` collects every class (the historical behavior).

  - `notebooks` — no notebooks from this repo's `selected_notebooks` blocks are
    collected, and no imports are extracted from them.
  - `code` — `requirements.txt` files under this repo's selections (including
    orphan, notebook-less directories) are not collected.
  - `data` — the repo's root `refdata_dependencies.yaml` is not collected and
    contributes no install files or environment variables (top-level spec-level
    `refdata_dependencies` / `environment_vars` sections are unaffected).

  The classes not listed are still collected normally, so a repo can, for
  example, contribute only data or only packages. The repo is always cloned.

```yaml
repositories:
  tike_content:
    url: https://github.com/spacetelescope/tike_content
    ref: main
  legacy_lab:
    url: https://github.com/spacetelescope/legacy_lab
    ref: v1.2.3
    ignore: [notebooks, code] # contributes ONLY its refdata_dependencies.yaml
```

`ignore` can also be toggled per-repo through `dev_overrides.repositories`.

### **dev_overrides**
This optional top-level section allows developers to temporarily override any top-level sections of the spec for development purposes without modifying the core production-ready configuration.

When the `--dev` CLI flag is used (or implicitly activated for curation workflows), `nbw` will apply these overrides. When the `--prod` flag is used, these overrides are explicitly ignored. When `--spec-disable-dev-overrides` is used, this section is deactivated.

The structure of `dev_overrides` mirrors the top-level sections it intends to override. For example, to override `repositories` (including `url` for forked development), `refdata_dependencies`, and `system.spi`:

```yaml
dev_overrides:
  repositories:
    your_repo_name:
      url: https://github.com/your-fork/your_repo_name # Override URL for forked development
      ref: your-dev-branch
    another_repo:
      ref: another-dev-ref
  refdata_dependencies:
    other_variables:
      YOUR_VAR: "dev_value"
  system:
    spi:
      ref: your-spi-dev-branch
```


### **selected_notebooks**

This section is a dictionary of "selection blocks". Each block has a unique name and defines a set of rules for selecting notebooks from the declared repositories. This is the heart of the wrangler spec as it also implies Python package (per-notebook `requirements.txt`) and data requirements (global per-repo `refdata_dependencies.yaml`).

Each selection block has the following fields:

  - **repo**: The name of a repository defined in the `repositories` section.
  - **root_directory**: Defines the root directory within the repository where the notebooks are stored.
  - **include_subdirs**: A list of subdirectories or regex patterns under `root_directory` to include.
  - **exclude_subdirs**: A list of subdirectories or regex patterns under `root_directory` to exclude.
  - **tests**: An optional dictionary to specify test configurations. For example, `tests: { papermill: false }` will disable the default `papermill` test for notebooks in this block.

The combination of `root_directory`, `include_subdirs`, and `exclude_subdirs` is flexible and allows different selection styles:

1. Pick notebook directories directly under `root_directory` as individual `include_subdirs` lines.  This avoids the clutter of repeating `root_directory` with each notebook in an otherwise simple explicit list.
2. To keep things simple, leave `root_directory` as an empty string and just include the full path from the root of the repo to the notebook directory in `include_subdirs`.
3. Use regular expressions in `include_subdirs` and `exclude_subdirs` to select notebooks based on patterns. For example, `include_subdirs: [".*"]` will include all notebooks under the `root_directory`.

> **Note on orphan `requirements.txt` files:** In addition to notebooks, `requirements.txt` files are discovered by globbing under `selected_notebooks` selections — including directories that contain only a `requirements.txt` and no notebooks. Such files are logged with an "(orphan)" prefix in the debug output. This allows package-only directories to contribute dependencies to the environment even when no notebooks are selected from them.

### **out**

This section is written to the spec by `nbw` during curation and contains the results of the curation process (found notebooks, resolved imports, compiled environment, etc.). Curators typically do not write to this section manually.

Known output fields include:

- **`data`**: Data dependencies collected from notebook repositories' `refdata_dependencies.yaml` files and the top-level `refdata_dependencies` section.
- **`repositories`**: Resolved repository information including `resolved_ref` for each repository.
- **`non_mamba_pip_package_files`**: A mapping of `requirements.txt` file paths to their expanded (sorted, version-pinned) package lists. This field is written during `--packages-compile` / `--curate` and reflects the pip requirements discovered via `SpecManager.get_requirements_files()` globbing, including orphan `requirements.txt` files in directories with no notebooks.
- **`mamba_locks`** (since spec 2.5, opt-in via `--env-lock`): A **list** of per-platform lock entries. Each entry is a mapping with `platform` (the conda subdir the entry is valid for), `locked` (capture timestamp), and `packages` — the fully-resolved package URLs pinned with their content hashes, **one package per list element** for readable, line-per-package diffs. Production reinstall/build requires a well-formed entry for the *current* machine's subdir, verifies that every lock covers the conda packages in `out.mamba_spec`, and replays it as `@EXPLICIT` with no re-solving; a missing or invalid entry fails closed. Development and unlocked curation retain the loose-solve path. Curation *without* `--env-lock` retires the entry for the architecture being curated (keeping other platforms' entries), so a stale lock never overrides fresh loose intent. Base and mission environments are locked independently; see "Locked (Explicit) Mamba Environments" in [Managing Environments](environments.md).
- **`spec_sha256`**: An sha256 hash of the spec when it was last saved, for integrity checking.
- **`date_updated`**: The timestamp when the spec was last updated.

### **refdata_dependencies**

This optional section allows for image-wide data dependencies defined directly in the wrangler spec. These dependencies are merged with any `refdata_dependencies.yaml` files discovered at the root of the notebook repositories.

This is useful for decoupling data definitions from specific notebook repositories, or for providing common data needed by all notebooks in the image.

The format follows the same structure as the repository-level `refdata_dependencies.yaml` files:
- **install_files**: A dictionary of data packages to download and unpack.
- **other_variables**: A dictionary of environment variables to set.

See [Reference Data Dependencies](refdata_dependencies.md) for more details on the format.

### **environment_vars**

Optional top-level dict of environment variable definitions authored directly in the wrangler spec, decoupled from data installation concerns. These take the same form as entries under `refdata_dependencies` -> `other_variables` — a mapping of `VAR_NAME: value`. Values may include `${VAR}` style resolution references. Variables defined here are merged into the nbw-spec data entry during `--data-curate` and flow through the normal `spec_exports` / `pantry_exports` pipeline, participate in cross-source env-conflict checking, and can be overridden via `dev_overrides.environment_vars`.

Example:

```yaml
environment_vars:
  MY_VAR: "hello"
  OTHER_PATH: "${HOME}/data"
dev_overrides:
  environment_vars:
    MY_VAR: "overridden"
    NEW_VAR: "new_value"
```


### **test_environment_vars**

Optional top-level dict of environment variables scoped only to the testing phase (notebook and import tests). These do **not** apply during curation, SPI build, or environment register steps. The format is the same as `environment_vars` — a mapping of `VAR_NAME: value`, where values may include `${VAR}` style resolution references that are resolved against the current `os.environ` at test time.

These variables are injected into `os.environ` just before each test run and can be overridden via `dev_overrides.test_environment_vars` when running with the `--dev` flag.

Example:

```yaml
environment_vars:
  DATA_DIR: "/opt/data"          # always available during curation
test_environment_vars:
  TEST_API_KEY: "mock_secret"     # only available during tests
  CRDS_PATH: "${HOME}/crds_mock/"
dev_overrides:
  test_environment_vars:
    TEST_API_KEY: "dev_key"       # overridden in dev mode
    NEW_TEST_VAR: "extra_value"   # added in dev mode
```

> **Legacy SPI fields:** `common_mamba_packages` and `common_pip_packages`
> remain supported for transitional SPI injection. Unified base and mission
> specs should instead record shared packages explicitly in the appropriate
> base or mission environment; they must not rely on an implicit common install.

### **extra_mamba_packages**
A list of additional mamba packages required specifically by your curated kernel environment.

### **common_mamba_packages**
A list of additional mamba packages required by your curated kernel environment that are *also* required by the science platform's base environment. When using SPI injection (`--inject-spi`), these packages are written to `common-hints.mamba` to ensure they are available across all environments in the image.

### **extra_pip_packages**
A list of additional pip packages required specifically by your curated kernel environment.

### **common_pip_packages**
A list of additional pip packages required by your curated kernel environment that are *also* required by the science platform's base environment. When using SPI injection (`--inject-spi`), these packages are written to `common-hints.pip` to ensure they are available across all environments in the image.

### **apt_packages**
A list of system-level packages to be installed via `apt-get`. When using SPI injection (`--inject-spi`), these packages are written to `apt-packages.txt` and will be installed during the image build process.

### **dockerfile_aux_sh**
A block of text that will be written to `environments/dockerfile-aux.sh` as-is during SPI injection (`--inject-spi`). This is nominally used for custom bash commands that need to be executed during the image build process.

### **system**
This section contains specifications for the system environment. It is updated by `nbw` automatically and should rarely need curator updates.

   - **spec_version**: The version of the specification being used (e.g., `2.3`). nb-wrangler validates this against its supported `WRANGLER_SPEC_VERSION`:
      - A spec version equal to `WRANGLER_SPEC_VERSION` is fully supported.
      - An older version triggers a deprecation warning suggesting an update.
      - A newer version triggers a warning that some features may not be recognized and nb-wrangler should be upgraded. See [Spec Validation](#spec-validation).
   - **archive_format**: The format used for archiving environments (e.g., `.tar`).
   - **primary_repo**: The name of the primary repository (must match a key in the `repositories` section). This repository is treated as the "owner" of the spec and is used to drive automated workflows.
   - **nb-wrangler**: A dictionary specifying the `nb-wrangler` repository to use for the curation process.
      - **repo**: The URL of the git repository.
      - **ref**: (Optional) The branch, tag, or commit hash to use.
   - **spi**: A dictionary specifying the Science Platform Images (SPI) repository to use.
      - **repo**: The URL of the git repository.
      - **ref**: (Optional) The branch, tag, or commit hash to use. Defaults to the repository's default branch.
   - **commands**: A dictionary for overriding Mamba and/or pip executables at the spec level. See [Custom Command Line Tools](#custom-command-line-tools) below. When using SPI injection (`--inject-spi`), these settings influence which `mamba`/`pip` commands are used during curation but are not injected into the SPI repo directly.
   - **spec_sha256**: An sha256 hash of the spec when it was last saved, for integrity checking. It is added by `nbw`.
   - **date_updated**: The timestamp when the spec was last updated.


## Spec Save and Integrity Contract

`nbw` (and `hubenv`, which shares the same `SpecManager`) treats the spec file as
curated content: writes are conservative, and integrity metadata is never churned.

- **One digest routine, two accepted forms.** `spec_sha256` is always computed and
  checked through a single designated routine. New stamps use the digest of the
  active hash mode: the canonical (0.10+) digest by default, or the pre-0.10 legacy
  digest when `--spec-legacy-sha256` is set. Validation permanently accepts either
  form, so specs stamped under either algorithm keep validating on either release.
- **Content-aware saving.** `date_updated` changes only when the actual spec content
  changes (the content fingerprint ignores `date_updated` and `spec_sha256`
  themselves). A save of unchanged content back to the source spec is a byte-for-byte
  no-op — this is what makes `--reinstall` and `--data-reinstall` preserve the
  existing hash and date: neither workflow mutates the source spec at all.
- **Copies preserve verifiable metadata.** A spec copy (into a live environment
  directory or a pantry shelf) of a spec whose stored hash validates is written
  byte-for-byte identical: hash and date carry over untouched.
- **Copies never propagate an unverifiable hash.** If the stored hash is missing or
  matches neither accepted digest, a copy is written *without* the hash line (the
  source keeps its stale hash untouched — sources are never mutated for
  cleanliness). When a hash update is explicitly requested (`--spec-update-hash`,
  or an `add_sha256` step), the hash is instead (re)stamped under the active mode.
- **`--spec-readonly`** refuses (error + abort) any save that *would* modify the
  source spec — a content change or a requested hash repair.
- **Atomic writes.** Every spec write goes through a temp file plus an atomic
  rename, preserving existing file permissions; a crash can never leave a
  truncated or missing spec.


### Custom Command Line Tools

The `system.commands` section in the wrangler spec allows overriding the Mamba and pip executables used during curation. This is useful when working with different mamba/pip implementations across environments or for testing.

```yaml
system:
  commands:
    mamba: /opt/micromamba/bin/micromamba   # Override the mamba executable
    pip: conda run -n base pip               # Override the pip executable
    favor: environment                         # See below
```

The `favor` field controls precedence when both this spec setting and the `NBW_MAMBA_CMD`/`NBW_PIP_CMD` environment variables are set:

- **`favor: spec`** (default): The spec values take priority over environment variables.
- **`favor: environment`**: The environment variables take priority over spec values.

Note that CLI flags `--mamba-cmd` and `--pip-cmd` always override both the spec and environment variable settings, regardless of `favor`.

For more details on precedence rules, see [Wrangling with custom tools](notebooks_and_environment.md#wrangling-with-custom-tools).

### **assets**

The optional `assets` section allows you to bundle static files from git repositories into the Docker image for use during notebook runtime or testing. This is useful for including configuration files, reference data, or other resources that the notebooks need at runtime but cannot be distributed via pip or mamba.

During SPI injection (`--inject-spi`) or standard curation workflows, `nb-wrangler` will:
1. Clone the specified repository at the given ref
2. Copy selected source paths to a local staging area
3. Generate an `install-assets.sh` script that copies the staged assets into their final destination in the Docker image

Two syntaxes are supported:

**Flat syntax (single item):**
```yaml
assets:
  - repo: https://github.com/example/config-repo.git
    ref: main
    source: config/production/settings.yaml
    destination: /opt/app/config/settings.yaml
```

**Grouped syntax (shared repository, multiple sources):**
```yaml
assets:
  - repo: https://github.com/example/shared-configs.git
    ref: v1.2.3
    items:
      - source: config/prod/
        destination: /opt/app/config/
      - source: templates/
        destination: /opt/app/templates/
```

The flat syntax copies one file. Grouped syntax clones the repo once and then copies each source item listed under `items` to its respective destination. When using grouped syntax with directory sources (paths ending in `/`), the folder is copied into the destination rather than appended to it. Individual files are placed *inside* the specified destination path.

Each asset entry supports the following fields:
- **repo**: The URL of a git repository containing the assets. Must match a repo already declared in `repositories`, or can be a new URL cloned just for this purpose.
- **ref**: (Optional) The git branch, tag, or commit hash. Defaults to `main`.
- **source**: The path within the repository to copy. Supports glob patterns and directories.
- **destination**: The destination path inside the Docker image where assets will be installed.
- **contents_only**: (Optional, directory sources only) When `true`, copies the *contents* of a source directory into the destination rather than the directory itself.

Assets are processed during SPI injection or curation for use within the containerized notebook environment. For example:

```yaml
assets:
  - repo: https://github.com/example/data-store.git
    ref: latest
    items:
      - source: models/
        destination: /opt/app/models/
        contents_only: true
      - source: config/model-config.yaml
        destination: /opt/app/config/model.yaml
```

This example clones the repository, copies all files under `models/` into `/opt/app/models/`, and places a single configuration file at `/opt/app/config/model.yaml`.

#### Asset Kinds and Install Metadata (spec 2.7)

Every asset declares exactly **one kind** (mutually exclusive):

- **`repo:`** — a git source (`source` required, `ref` optional). Reproducible
  because the ref resolves to a commit recorded in `out.repositories`.
- **`uri:`** — an http(s) download that **must** carry a `sha256` content pin
  (bare 64-hex form). nbw downloads at injection time, verifies the digest,
  and stages the verified bytes; nothing floats into the image unpinned.
- **`inline:`** — literal file content written into the build context as-is.
  Pinned by construction; ideal for small configs and rc-style files. Inline
  entries take no `source`, `ref`, `contents_only`, or `sha256` fields.

Each entry also supports optional install metadata applied by the generated
`install-assets.sh` **after** the copy:

- **`owner`** / **`group`**: POSIX user/group name or numeric id. When either
  is declared, `chown -R` is applied to the destination (the undeclared half
  defaults to `root`). When neither is declared no `chown` runs at all —
  ownership stays what the copying user produces (historical behavior).
- **`mode`**: octal string (e.g. `"0755"`). When declared, `chmod -R` is
  applied to the destination; executables must declare it. When absent, mode
  is untouched (historical behavior).

```yaml
assets:
  - inline: |
      #!/bin/bash -eu
      echo "initialized"
    destination: /opt/environments/base-init.sh
    mode: "0755"
  - uri: https://example.com/tools/some-tool
    sha256: 3f01b858d88960f864cad56a03d2425955ae3951a979378da612af960c5f6b59
    destination: /usr/local/bin/some-tool
    owner: root
    group: root
    mode: "0755"
```

`uri`/`inline` kinds and the `owner`/`group`/`mode`/`sha256` fields are 2.7
features: using them on a spec that *declares* an older `system.spec_version`
produces a warning (the spec still validates). Plain `repo` assets behave
exactly as before on every spec version.

`assets` also participates in `dev_overrides` with full-replacement semantics:
a `dev_overrides.assets` list (in `--dev` mode) replaces the top-level list
entirely, like the package lists.

### **Package-List Dev Overrides**

In addition to overriding scalar/section values (repositories, data definitions, SPI refs), `dev_overrides` also supports full-replacement overrides for the five top-level package-list fields: `extra_mamba_packages`, `common_mamba_packages`, `extra_pip_packages`, `common_pip_packages`, and `apt_packages`.

When a package list appears under `dev_overrides` **and** `--dev` mode is active, it **replaces** (rather than appends to) the top-level value. An empty override list clears the base list entirely. In `--prod` mode these overrides are ignored and the top-level lists are used as-is.

```yaml
# Production spec: base package set
extra_pip_packages:
  - boto3
common_pip_packages:
  - bqplot>=0.12.47,<0.13

dev_overrides:
  extra_pip_packages:          # replaces top-level list in --dev mode only
    - my-dev-fork-pkg @ git+https://github.com/myorg/boto3.git@feature-branch
  common_pip_packages: []       # clears all common pip packages for dev testing
```

These keys are validated against the spec's keyword allow-list, so unknown keywords inside a `dev_overrides` block (e.g. typos like `extra_mamba_package`) will produce an error during validation.

## Chained Specs and Images (spec 2.6)

Wrangler specs can **chain**. The general abstraction is identical at every
level of the chain: the host Dockerfile installs a minimum of apt packages
required to support wrangler, and then wrangler specifies additional files to
install (where and how), apt packages, a mamba environment and packages, pip
packages, and a shell script that runs as root to perform arbitrary tasks —
roughly in that sequence. In this way images cascade and are all structurally
similar and capable of the same reproducibility, all managed by nb-wrangler,
rather than the base image being built by a completely different process.

A spec declares its place in the chain with exactly **one** of two mutually
exclusive top-level sections:

### **root_image** (root / base specs)

A spec carrying `root_image` is a **root (base) spec**: its ultimate build
input is a generic OS server image, pinned by content digest, and everything
above the OS is wrangler-managed. Root/base specs curate no notebooks (the
`repositories` required-key check is exempted), and their package lists define
the base platform — the conda root environment, made byte-reproducible by
curating with `--env-lock` (see `out.mamba_locks`).

```yaml
root_image:
  name: debian:13
  digest: sha256:d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f809
  micromamba:            # required for production unified root specs
    name: mambaorg/micromamba:2.10.0
    digest: sha256:e1476182cd40eb1f7c0cfae4adec9bfd78f3d7f05c61368306abfdc8939c1198
```

- **name**: the generic OS image (name, optional tag). Required.
- **digest**: `sha256:<64 hex>` content digest. Required.
- **micromamba**: pinned micromamba stage image (`name` + `digest`), mirroring
  how the unified Dockerfile pins its solver binary. It remains optional for
  schema/development compatibility, but is required for production unified
  root specs.

### **base** (base-derived / mission specs)

A spec carrying `base` is a **base-derived (mission) spec**: its image is
built `FROM` the digest-pinned base image instance (the *authoritative* input)
and `nbw --reinstall` inside that running base image creates the mission
kernel environment. The section also points at the base *spec* so the base can
be regenerated and audited from source.

```yaml
base:
  spec:
    repo: https://github.com/spacetelescope/nb-wrangler-images.git
    ref: <full-40-character-commit>
    path: specs/unified/unified-2026.1.yaml
    spec_sha256: <bare-64-hex-canonical-digest>
  image:
    name: ghcr.io/spacetelescope/nb-wrangler-images/unified:2026.1
    digest: sha256:d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f809
```

- **spec**: regeneration/audit pointer to the base wrangler spec. `repo` and
  `path` are required. `ref` and `spec_sha256` remain optional for schema and
  development compatibility; production mission specs require a full commit
  ref and the bare (no `sha256:` prefix) canonical digest of the base spec.
- **image**: the pinned base image instance. `name` and `digest`
  (`sha256:<64 hex>`) required. The digest wins at build time: it is what the
  mission `FROM` resolves to.

### Chain rules

- `root_image` and `base` are **mutually exclusive**: a spec is either a root
  (base) spec or a base-derived spec, never both.
- Specs carrying either section are exempt from the `repositories`
  required-key check (they curate no notebook repositories by design).
- Both sections require the spec to declare `spec_version` 2.6 or later;
  using them with an older declared version produces a warning.
- **Schema and development validation are permissive.** Plain
  `--spec-validate` checks structure only and does not perform repository or
  Docker I/O. Development overrides retain their existing behavior.
- **Production chain preflight fails closed.** After mode resolution and
  before environment setup or workflow mutations, production chain actions
  require pinned OS and micromamba inputs for root specs, immutable
  `base.spec` refs and canonical hashes for missions, verifies the mission
  spec hash, and requires commit-pinned VCS inputs. The preflight loads the
  referenced base from a clean exact-commit checkout, verifies its canonical
  pointer hash (and any stored hash) and root inputs, checks
  mission/base environment and lock separation, and verifies the authoritative
  base image digest. A missing or mismatched input aborts the run.
- **Mission compilation is isolated.** A `base` spec solves only its own
  environment definition, mission `extra_*` packages, selected notebook
  requirements, and `TARGET_PACKAGES`. It does not consume common/SPI inputs or
  referenced-base specs, outputs, or locks. Root-base and standalone transitional
  behavior remains unchanged.
- **Root curation is isolated; build execution is still pending.** Root-image
  curation/reinstall uses a dedicated runtime prefix while retaining the
  published `python3`/`base` identities. Chain-aware image-build input
  generation, base/mission image builds, and FROM-digest wiring remain
  follow-on work; the preflight does not imply those workflows are complete.

Sample specs: `sample-specs/base-spec-demo.yaml` (root) and
`sample-specs/mission-on-base-demo.yaml` (base-derived).