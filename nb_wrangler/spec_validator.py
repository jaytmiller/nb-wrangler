"""Spec validation logic extracted from SpecManager."""

import re

from .logger import WranglerLoggable
from .constants import (
    WRANGLER_SPEC_VERSION,
    VALID_ARCHIVE_FORMATS,
    IGNOREABLE_CONTRIBUTIONS,
)

# Chainable specs (2.6). Spec version at which ``root_image``/``base`` were
# introduced; using them on an older declared version only warns.
CHAIN_SPEC_MIN_VERSION = 2.6

# Asset kinds ``uri``/``inline`` and the per-entry install-metadata fields
# (``owner``/``group``/``mode``/``sha256``) are 2.7 features; using them on a
# spec declaring an older spec_version only warns.
ASSET_FEATURE_MIN_VERSION = 2.7

# Pin forms: an image digest (``sha256:<64 hex>``) and the bare-hex form of
# ``base.spec.spec_sha256`` (matching ``canonical_spec_sha256`` output).
IMAGE_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
SPEC_SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-fA-F]{40}")
VCS_URL_RE = re.compile(
    r"(?:(?:git\+|git://|git@)\S+|"
    r"https?://(?:raw\.githubusercontent\.com/\S+|"
    r"(?:www\.)?github\.com/\S+/(?:blob|raw|tree)/\S+)|"
    r"https?://\S+\.git(?:@\S+)?)"
)

# Asset install-metadata formats: octal mode and POSIX-ish user/group names
# (numeric uid/gid permitted, matching docker-stacks convention).
ASSET_MODE_RE = re.compile(r"[0-7]{3,4}")
ASSET_OWNER_RE = re.compile(r"[a-z_][a-z0-9_-]*|[0-9]+")

# Presence of any of these keys marks an asset entry as using 2.7 features.
ASSET_FEATURE_KEYS = ("uri", "inline", "owner", "group", "mode", "sha256")


class SpecValidator(WranglerLoggable):
    """Handles comprehensive validation of the wrangler specification."""

    def __init__(self, spec_manager):
        super().__init__()
        self.sm = spec_manager

    def validate(self) -> bool:
        """Perform schema validation without production provenance I/O."""
        return self._validate_schema()

    def _validate_schema(self) -> bool:
        """Validate only the spec schema, without production provenance I/O."""
        if not self.sm._spec:
            return self.logger.error("Spec did not loaded / defined, cannot validate.")

        return (
            self._validate_top_level_structure()
            and self._validate_dev_overrides_section()
            and self._validate_environment_spec()
            and self._validate_repositories_section()
            and self._validate_refdata_dependencies_section()
            and self._validate_notebook_selections_section()
            and self._validate_assets_section()
            and self._validate_system()
            and self._validate_spi_section()
            and self._validate_nb_wrangler_section()
            and self._validate_chain_sections()
        )

    def _validate_production(self) -> bool:
        """Validate production-only chain rules without performing I/O."""
        if not ("root_image" in self.sm._spec or "base" in self.sm._spec):
            return True  # Legacy standalone specs retain their existing behavior.
        out = self.sm._spec.get("out")
        if out is not None and not isinstance(out, dict):
            return self.logger.error("The 'out' section must be a dictionary.")
        no_errors = True
        if "root_image" in self.sm._spec:
            no_errors = self._validate_production_root_inputs() and no_errors
        if "base" in self.sm._spec:
            no_errors = self._validate_production_base_spec() and no_errors
            no_errors = self._validate_mission_ownership() and no_errors
        return self._validate_production_vcs_inputs() and no_errors

    def _validate_production_root_inputs(self) -> bool:
        """Require both root image stages to be pinned in production."""
        no_errors = self._validate_root_image_section()
        root = self.sm._spec.get("root_image") or {}
        if isinstance(root, dict) and not root.get("micromamba"):
            no_errors = (
                self.logger.error(
                    "Production unified root specs require a pinned micromamba input."
                )
                and no_errors
            )
        return no_errors

    def _validate_production_base_spec(self) -> bool:
        """Require an immutable, hashed base-spec pointer in production."""
        base = self.sm._spec.get("base") or {}
        block = base.get("spec") if isinstance(base, dict) else {}
        if not isinstance(block, dict):
            return True  # The schema check reports malformed blocks.
        no_errors = True
        ref = block.get("ref")
        if not isinstance(ref, str) or not COMMIT_RE.fullmatch(ref):
            no_errors = (
                self.logger.error(
                    "Production mission specs require 'base.spec.ref' to be "
                    "a full 40-character commit hash."
                )
                and no_errors
            )
        hash_value = block.get("spec_sha256")
        if not isinstance(hash_value, str) or not SPEC_SHA256_RE.fullmatch(hash_value):
            no_errors = (
                self.logger.error(
                    "Production mission specs require 'base.spec.spec_sha256' "
                    "to be a bare 64-character hex digest."
                )
                and no_errors
            )
        return no_errors

    def _validate_mission_ownership(self) -> bool:
        """Reject base aliases and legacy common inputs in mission specs."""
        header = self.sm.header
        out = self.sm._spec.get("out") or {}
        if not isinstance(out, dict):
            out = {}
        base_names = {"base", "python", "python3"}
        if (
            header.get("environment_name") in base_names
            or header.get("kernel_name") in base_names
            or out.get("kernel_name") in base_names
        ):
            return self.logger.error(
                "Production mission specs must define a distinct mission "
                "environment, not the base environment."
            )
        no_errors = True
        for key in ("common_mamba_packages", "common_pip_packages"):
            if self.sm._spec.get(key):
                no_errors = (
                    self.logger.error(
                        f"Production mission spec cannot use base-owned '{key}'."
                    )
                    and no_errors
                )
        return no_errors

    def _require_commit_ref(self, ref, description: str) -> bool:
        if isinstance(ref, str) and COMMIT_RE.fullmatch(ref):
            return True
        return self.logger.error(
            f"Production input '{description}' must be a full commit hash."
        )

    def _validate_repository_ref_mapping(self, repositories, prefix: str) -> bool:
        """Require commit refs in one repository mapping."""
        no_errors = True
        if not isinstance(repositories, dict):
            return no_errors
        for name, repo in repositories.items():
            if isinstance(repo, dict) and repo.get("url"):
                no_errors = (
                    self._require_commit_ref(repo.get("ref"), f"{prefix}.{name}.ref")
                    and no_errors
                )
        return no_errors

    def _validate_system_vcs_refs(self, system: dict) -> bool:
        """Require commit refs for SPI and wrangler repository inputs."""
        no_errors = True
        for section in ("spi", "nb-wrangler"):
            block = system.get(section) or {}
            if isinstance(block, dict) and block.get("repo"):
                no_errors = (
                    self._require_commit_ref(block.get("ref"), f"system.{section}.ref")
                    and no_errors
                )
        return no_errors

    def _validate_production_vcs_refs(self) -> bool:
        """Require commit refs for repository-shaped production inputs."""
        no_errors = self._validate_repository_ref_mapping(
            self.sm._spec.get("repositories") or {}, "repositories"
        )
        system = self.sm._spec.get("system") or {}
        if isinstance(system, dict):
            no_errors = self._validate_system_vcs_refs(system) and no_errors
        out = self.sm._spec.get("out") or {}
        if isinstance(out, dict):
            no_errors = (
                self._validate_repository_ref_mapping(
                    out.get("repositories") or {}, "out.repositories"
                )
                and no_errors
            )
        return no_errors

    def _validate_production_asset_refs(self) -> bool:
        """Require commit refs for repository-backed asset entries."""
        from .spec_manager import SpecManager

        no_errors = True
        assets = SpecManager.flatten_asset_entries(self.sm._spec.get("assets") or [])
        for index, asset in enumerate(assets):
            if asset.get("repo"):
                no_errors = (
                    self._require_commit_ref(asset.get("ref"), f"assets[{index}].ref")
                    and no_errors
                )
        return no_errors

    def _validate_production_package_vcs(self) -> bool:
        """Reject floating VCS URLs in package and inline inputs."""
        no_errors = True
        package_fields = (
            "extra_mamba_packages",
            "common_mamba_packages",
            "extra_pip_packages",
            "common_pip_packages",
            "override_pip_versions",
        )
        for field in package_fields:
            for index, package in enumerate(self.sm._spec.get(field) or []):
                no_errors = (
                    self._validate_vcs_text(package, f"{field}[{index}]") and no_errors
                )
        inline = getattr(self.sm, "inline_mamba_spec", None)
        if inline is not None:
            no_errors = (
                self._validate_vcs_text(inline, "inline_mamba_spec") and no_errors
            )
        return no_errors

    def _validate_production_compiled_vcs(self) -> bool:
        """Reject floating VCS URLs in compiled and auxiliary inputs."""
        no_errors = True
        out = self.sm._spec.get("out") or {}
        if not isinstance(out, dict):
            out = {}
        for field, value in out.items():
            if field != "repositories":
                no_errors = self._validate_vcs_text(value, f"out.{field}") and no_errors
        for field in ("refdata_dependencies", "dockerfile_aux_sh", "environment_spec"):
            no_errors = (
                self._validate_vcs_text(self.sm._spec.get(field), f"{field}")
                and no_errors
            )
        return no_errors

    def _validate_production_vcs_text_inputs(self) -> bool:
        """Reject floating VCS URLs in assets, packages, and compiled inputs."""
        no_errors = self._validate_production_asset_refs()
        no_errors = self._validate_production_package_vcs() and no_errors
        return self._validate_production_compiled_vcs() and no_errors

    def _validate_production_vcs_inputs(self) -> bool:
        """Reject floating repository, asset, and package VCS inputs."""
        no_errors = self._validate_production_vcs_refs()
        return self._validate_production_vcs_text_inputs() and no_errors

    @staticmethod
    def _vcs_ref_from_url(token: str) -> str:
        """Extract the ref from Git, raw GitHub, or GitHub blob URLs."""
        parts = token.split("/")
        if "raw.githubusercontent.com" in parts:
            index = parts.index("raw.githubusercontent.com")
            return parts[index + 3] if len(parts) > index + 3 else ""
        for index in range(5, len(parts) - 1):
            if parts[index] in {"blob", "raw", "tree"}:
                return parts[index + 1]
        return token.rsplit("@", 1)[-1] if "@" in token else ""

    def _validate_vcs_text(self, value, description: str) -> bool:
        """Recursively check VCS URLs in a package or compiled spec string."""
        if isinstance(value, dict):
            no_errors = True
            for key, item in value.items():
                no_errors = (
                    self._validate_vcs_text(item, f"{description}.{key}") and no_errors
                )
            return no_errors
        if isinstance(value, (list, tuple)):
            no_errors = True
            for index, item in enumerate(value):
                no_errors = (
                    self._validate_vcs_text(item, f"{description}[{index}]")
                    and no_errors
                )
            return no_errors
        if not isinstance(value, str):
            return True
        no_errors = True
        for match in VCS_URL_RE.finditer(value):
            token = match.group(0).rstrip(";,)]}").split("#", 1)[0]
            token = token.split("?", 1)[0]
            ref = self._vcs_ref_from_url(token).split("&", 1)[0]
            if not COMMIT_RE.fullmatch(ref):
                no_errors = (
                    self.logger.error(
                        f"Production VCS input '{description}' must be pinned "
                        "to a full commit hash."
                    )
                    and no_errors
                )
        return no_errors

    def _validate_mission_kernel_separation(self, mission_out, base_out) -> bool:
        """Reject reused or aliased base kernel names."""
        mission_kernel = mission_out.get("kernel_name")
        base_kernel = base_out.get("kernel_name")
        base_aliases = {"base", "python", "python3"}
        same_kernel = mission_kernel and mission_kernel == base_kernel
        both_base = mission_kernel in base_aliases and base_kernel in base_aliases
        if same_kernel or both_base:
            return self.logger.error(
                "Mission spec cannot reuse the base kernel/environment."
            )
        return True

    def _validate_mission_environment_names(self, base_sm) -> bool:
        """Require distinct base and mission environment/kernel names."""
        mission_env = self._chain_environment_name(self.sm)
        base_env = self._chain_environment_name(base_sm)
        no_errors = True
        if mission_env and mission_env == base_env:
            no_errors = (
                self.logger.error(
                    "Mission and base specs must use distinct environment names."
                )
                and no_errors
            )
        mission_out = self.sm._spec.get("out") or {}
        base_out = base_sm._spec.get("out") or {}
        if not isinstance(mission_out, dict):
            mission_out = {}
        if not isinstance(base_out, dict):
            base_out = {}
        return (
            self._validate_mission_kernel_separation(mission_out, base_out)
            and no_errors
        )

    def _validate_mission_lock_separation(self, base_sm) -> bool:
        """Reject copied compiled environment and lock outputs."""
        mission_out = self.sm._spec.get("out") or {}
        base_out = base_sm._spec.get("out") or {}
        if not isinstance(mission_out, dict):
            mission_out = {}
        if not isinstance(base_out, dict):
            base_out = {}
        no_errors = True
        for key in (
            "mamba_spec",
            "mamba_locks",
            "mamba_package_map",
            "pip_compiler_output",
            "pip_map",
            "package_versions",
            "pip_requirement_files",
        ):
            if (
                mission_out.get(key)
                and base_out.get(key)
                and mission_out[key] == base_out[key]
            ):
                no_errors = (
                    self.logger.error(f"Mission spec cannot redefine the base '{key}'.")
                    and no_errors
                )
        return no_errors

    def _validate_mission_definition_separation(self, base_sm) -> bool:
        """Reject copied external or inline environment definitions."""
        no_errors = True
        for attr in ("environment_spec", "inline_mamba_spec"):
            mission_value = getattr(self.sm, attr, None)
            base_value = getattr(base_sm, attr, None)
            if mission_value is not None and mission_value == base_value:
                no_errors = (
                    self.logger.error(
                        f"Mission spec cannot redefine the base '{attr}'."
                    )
                    and no_errors
                )
        return no_errors

    def _validate_mission_separation(self, base_sm) -> bool:
        """Reject copied base environment definitions and lock state."""
        no_errors = self._validate_mission_environment_names(base_sm)
        no_errors = self._validate_mission_lock_separation(base_sm) and no_errors
        return self._validate_mission_definition_separation(base_sm) and no_errors

    @staticmethod
    def _chain_environment_name(sm) -> str | None:
        header = sm.header
        kernel = header.get("environment_name") or header.get("kernel_name")
        if not kernel:
            inline = getattr(sm, "inline_mamba_spec", None) or {}
            kernel = inline.get("name")
        if not kernel:
            out = sm._spec.get("out") or {}
            kernel = out.get("kernel_name") if isinstance(out, dict) else None
        if kernel in ("base", "python", "python3"):
            return "base"
        return kernel or header.get("image_name")

    def _validate_top_level_structure(self) -> bool:
        """Validate top-level structure."""
        no_errors = True
        for field in self.sm.REQUIRED_KEYWORDS:
            if field not in self.sm._spec:
                # Chainable specs (2.6): a root (base) spec or a base-derived
                # spec carries no notebook repositories by design; the
                # ``repositories`` requirement applies only to standalone
                # notebook-curation specs.
                if field == "repositories" and (
                    "root_image" in self.sm._spec or "base" in self.sm._spec
                ):
                    continue
                no_errors = self.logger.error(f"Missing required field: {field}")

        for key in self.sm._spec:
            if key not in self.sm.ALLOWED_KEYWORDS:
                # The concatenated mamba spec can add top-level keys like 'name', 'channels', etc.
                # We allow these only if an inline spec is detected.
                if self.sm.inline_mamba_spec is None:
                    no_errors = self.logger.error(f"Unknown top-level keyword: {key}")

        return no_errors

    def _validate_environment_spec(self) -> bool:
        """
        Validates the environment definition method.

        A wrangler-side definition may use `python_version` (simple definition)
        and/or an inline mamba spec (second YAML document); the two may
        coexist, in which case the header values take precedence over the
        inline spec's name/python pin (resolved at the consuming side).  An
        external `environment_spec` remains mutually exclusive with both.
        """
        no_errors = True

        # Check which environment definition method is used
        has_python_version = "python_version" in self.sm.header
        has_inline_mamba_spec = self.sm.inline_mamba_spec is not None
        has_environment_spec = self.sm.environment_spec is not None

        if has_environment_spec and (has_python_version or has_inline_mamba_spec):
            return self.logger.error(
                "Multiple environment definitions found. `environment_spec` "
                "is mutually exclusive with `python_version` and an inline mamba spec."
            )
        if not (has_python_version or has_inline_mamba_spec or has_environment_spec):
            return self.logger.error(
                "No environment definition found. Specify `python_version`, an inline mamba spec, or an external `environment_spec`."
            )

        # Validate the specific method used (inline wins over simple for
        # hybrid specs, external is exclusive and checked above)
        if has_environment_spec:
            no_errors = self._validate_external_spec() and no_errors
        elif has_inline_mamba_spec:
            no_errors = self._validate_inline_spec() and no_errors
        else:  # has_python_version
            no_errors = self._validate_simple_definition() and no_errors

        # Validate header fields
        no_errors = (
            self._validate_header_fields(
                has_python_version, has_inline_mamba_spec, has_environment_spec
            )
            and no_errors
        )

        return no_errors

    def _validate_simple_definition(self) -> bool:
        """Validate simple definition (python_version in header)."""
        no_errors = True
        if "kernel_name" not in self.sm.header:
            no_errors = (
                self.logger.error(
                    "Missing `kernel_name` in `image_spec_header` for simple definition mode."
                )
                and no_errors
            )
        if "display_name" not in self.sm.header:
            self.logger.warning(
                "Missing `display_name` in `image_spec_header`. It will default to `kernel_name`."
            )
        return no_errors

    def _validate_inline_spec(self) -> bool:
        """Validate inline mamba spec (second YAML document).

        The header may also carry ``kernel_name``/``python_version`` — they
        coexist with the inline mamba spec and take precedence over its
        ``name``/python pin when resolved by the consumer.  This validator
        only requires the second document to be a dict with a ``name`` field.
        """
        no_errors = True
        if (
            not isinstance(self.sm.inline_mamba_spec, dict)
            or "name" not in self.sm.inline_mamba_spec
        ):
            no_errors = (
                self.logger.error(
                    "The inline mamba spec (second YAML document) must be a dictionary and have a `name` field."
                )
                and no_errors
            )
        return no_errors

    def _validate_external_spec(self) -> bool:
        """Validate external environment spec."""
        no_errors = True
        if "python_version" in self.sm.header:
            no_errors = (
                self.logger.error(
                    "`python_version` must not be in the header when using an external spec."
                )
                and no_errors
            )
        if "kernel_name" in self.sm.header:
            no_errors = (
                self.logger.error(
                    "`kernel_name` must not be in the header when using an external spec."
                )
                and no_errors
            )
        if not isinstance(self.sm.environment_spec, dict):
            no_errors = (
                self.logger.error("`environment_spec` must be a dictionary.")
                and no_errors
            )
        else:
            has_uri = "uri" in self.sm.environment_spec
            has_repo = "repo" in self.sm.environment_spec
            has_path = "path" in self.sm.environment_spec

            if not (has_uri or (has_repo and has_path)):
                no_errors = (
                    self.logger.error(
                        "`environment_spec` must contain either a `uri` key or both `repo` and `path` keys."
                    )
                    and no_errors
                )
            if has_uri and (has_repo or has_path):
                no_errors = (
                    self.logger.error(
                        "In `environment_spec`, `uri` cannot be mixed with `repo` or `path`."
                    )
                    and no_errors
                )
            if (
                has_repo
                and self.sm.environment_spec["repo"] not in self.sm.repositories
            ):
                no_errors = (
                    self.logger.error(
                        f"Unknown repository '{self.sm.environment_spec['repo']}' referenced in `environment_spec`."
                    )
                    and no_errors
                )
        return no_errors

    def _validate_header_fields(
        self, has_python_version, has_inline_mamba_spec, has_environment_spec
    ) -> bool:
        """Validate header fields based on which environment method is used."""
        no_errors = True
        for field in self.sm.REQUIRED_KEYWORDS["image_spec_header"]:
            # Skip validation for fields that are optional when using other methods
            if field == "kernel_name" and (
                has_inline_mamba_spec or has_environment_spec
            ):
                continue
            if field == "python_version" and (
                has_inline_mamba_spec or has_environment_spec
            ):
                continue

            if field not in self.sm.header:
                no_errors = (
                    self.logger.error(
                        f"Missing required field in image_spec_header: {field}"
                    )
                    and no_errors
                )

        for key in self.sm.header:
            if key not in self.sm.ALLOWED_KEYWORDS["image_spec_header"]:
                no_errors = (
                    self.logger.error(f"Unknown keyword in image_spec_header: {key}")
                    and no_errors
                )
        return no_errors

    def _validate_repositories_section(self) -> bool:
        """Validate repositories section."""
        no_errors = True
        if not self.sm.repositories:
            self.logger.debug("No repositories specified.")
        for name, repo in self.sm.repositories.items():
            for key in repo:
                if key not in self.sm.ALLOWED_KEYWORDS["repositories"]:
                    no_errors = self.logger.error(
                        f"Unknown keyword '{key}' in repository '{name}'."
                    )
            if "url" not in repo:
                no_errors = self.logger.error(
                    f"Missing required 'url' field in repository '{name}'."
                )
            if "ignore" in repo:
                no_errors = (
                    self._validate_repo_ignore(name, repo["ignore"]) and no_errors
                )
        return no_errors

    def _validate_repo_ignore(self, name: str, ignore) -> bool:
        """Validate a repository's optional 'ignore' contribution-class list.

        The value must be a list and every entry must name a known
        contribution class; an absent ``ignore`` collects every class.
        """
        if not isinstance(ignore, list):
            return self.logger.error(
                f"Invalid 'ignore' in repository '{name}': must be a list of "
                f"contribution classes from {IGNOREABLE_CONTRIBUTIONS}."
            )
        unknown = [cls for cls in ignore if cls not in IGNOREABLE_CONTRIBUTIONS]
        if unknown:
            return self.logger.error(
                f"Unknown ignored contribution class(s) {unknown} in repository "
                f"'{name}'; allowed: {IGNOREABLE_CONTRIBUTIONS}."
            )
        return True

    def _validate_refdata_dependencies_section(self) -> bool:
        """Validate refdata_dependencies section."""
        if "refdata_dependencies" not in self.sm._spec:
            return True

        from .data_manager import RefdataSpec

        try:
            RefdataSpec.from_dict(
                "wrangler_spec", self.sm._spec["refdata_dependencies"]
            )
            return True
        except ValueError as e:
            return self.logger.error(f"Invalid 'refdata_dependencies' in spec: {e}")

    def _validate_notebook_selections_section(self) -> bool:
        """Validate selected_notebooks section."""
        no_errors = True
        if not self.sm.notebook_selections:
            self.logger.debug("selected_notebooks is not specified.")
        for name, selection in self.sm.notebook_selections.items():
            for key in selection:
                if key not in self.sm.ALLOWED_KEYWORDS["selected_notebooks"]:
                    no_errors = self.logger.error(
                        f"Unknown keyword '{key}' in notebook selection '{name}'."
                    )
            if "repo" not in selection:
                no_errors = self.logger.error(
                    f"Missing required 'repo' field in notebook selection '{name}'."
                )
            elif selection["repo"] not in self.sm.repositories:
                no_errors = self.logger.error(
                    f"Unknown repo '{selection['repo']}' in notebook selection '{name}'."
                )
            if "include_subdirs" not in selection:
                no_errors = self.logger.error(
                    f"Missing required 'include_subdirs' field in notebook selection '{name}'."
                )
        return no_errors

    # ------------------------ Assets (spec 2.7) ------------------------------

    def _validate_assets_section(self) -> bool:
        """Validate the ``assets`` section: the spec-driven copy list.

        Every entry declares exactly one kind: ``repo`` (git), ``uri``
        (http(s), mandatory ``sha256`` content pin), or ``inline`` (literal
        content, pinned by construction). ``owner``/``group``/``mode`` are
        optional install metadata applied at the fixed asset install point.
        ``uri``/``inline`` kinds and the metadata fields are 2.7 features;
        using them on a spec declaring an older spec_version warns.
        """
        raw = self.sm._spec.get("assets")
        if raw is None:
            return True
        if not isinstance(raw, list):
            return self.logger.error("'assets' must be a list.")
        no_errors = self._validate_asset_parents(raw)
        # Only flatten once every raw entry is known to be a mapping;
        # flatten_asset_entries assumes dicts at the top level.
        if not all(isinstance(entry, dict) for entry in raw):
            return no_errors
        # Lazy import: spec_manager imports this module at load time.
        from .spec_manager import SpecManager

        feature = False
        for asset in SpecManager.flatten_asset_entries(raw):
            entry_ok, entry_feature = self._validate_asset_entry(asset)
            no_errors = entry_ok and no_errors
            feature = feature or entry_feature
        if feature:
            self._warn_asset_feature_version()
        return no_errors

    def _validate_asset_parents(self, raw) -> bool:
        """Validate raw (pre-flatten) asset entries: dicts, grouped repo, keys."""
        no_errors = True
        for entry in raw:
            if not isinstance(entry, dict):
                no_errors = (
                    self.logger.error(
                        "Asset entries must be dictionaries; "
                        f"got {type(entry).__name__}."
                    )
                    and no_errors
                )
                continue
            grouped = "items" in entry
            if grouped and "repo" not in entry:
                no_errors = (
                    self.logger.error(
                        "Grouped asset parent (with 'items') requires 'repo'."
                    )
                    and no_errors
                )
            # Grouped parents may only carry repo/ref/items; any other
            # parent-level key would be silently dropped when flattening.
            allowed = (
                {"repo", "ref", "items"}
                if grouped
                else set(self.sm.ALLOWED_KEYWORDS["assets"][0])
            )
            for key in entry:
                if key not in allowed:
                    no_errors = (
                        self.logger.error(f"Unknown keyword '{key}' in asset entry.")
                        and no_errors
                    )
        return no_errors

    def _validate_asset_entry(self, asset) -> tuple[bool, bool]:
        """Validate one flattened asset entry.

        Returns ``(no_errors, uses_2_7_feature)``.
        """
        feature = any(key in asset for key in ASSET_FEATURE_KEYS)
        kinds = [kind for kind in ("repo", "uri", "inline") if kind in asset]
        kind_ok = len(kinds) == 1
        if not kind_ok:
            self.logger.error(
                f"Asset entry must declare exactly one kind (repo/uri/inline); "
                f"found: {kinds if kinds else 'none'}."
            )
        kind = kinds[0] if kinds else "repo"
        destination = asset.get("destination")
        dest_ok = isinstance(destination, str) and bool(destination.strip())
        if not dest_ok:
            self.logger.error("Asset entry requires a 'destination' path.")
        no_errors = dest_ok and kind_ok
        checker = {
            "repo": self._check_repo_asset,
            "uri": self._check_uri_asset,
            "inline": self._check_inline_asset,
        }[kind]
        no_errors = checker(asset) and no_errors
        return self._check_asset_metadata(asset) and no_errors, feature

    def _check_repo_asset(self, asset) -> bool:
        """Repo-kind check: a git source path is required."""
        source = asset.get("source")
        if not isinstance(source, str) or not source.strip():
            return self.logger.error("Repo asset entry requires a 'source' path.")
        return True

    def _check_uri_asset(self, asset) -> bool:
        """Uri-kind check: URL plus mandatory content pin, no git fields."""
        no_errors = True
        uri = asset.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            no_errors = (
                self.logger.error("Uri asset entry requires a 'uri' URL.") and no_errors
            )
        if "source" in asset or "contents_only" in asset:
            no_errors = (
                self.logger.error(
                    "Uri assets take no 'source'/'contents_only'; the whole "
                    "downloaded file is the asset."
                )
                and no_errors
            )
        hash_value = asset.get("sha256")
        if not isinstance(hash_value, str) or not SPEC_SHA256_RE.fullmatch(hash_value):
            no_errors = (
                self.logger.error(
                    "Uri assets require a 'sha256' pin: 64 lowercase hex "
                    "characters (bare form)."
                )
                and no_errors
            )
        return no_errors

    def _check_inline_asset(self, asset) -> bool:
        """Inline-kind check: literal text, no git/pin fields."""
        no_errors = True
        if not isinstance(asset.get("inline"), str):
            no_errors = self.logger.error(
                "Inline asset entry requires string 'inline' content."
            )
        for forbidden in ("source", "contents_only", "sha256", "ref"):
            if forbidden in asset:
                no_errors = (
                    self.logger.error(f"Inline assets take no '{forbidden}' field.")
                    and no_errors
                )
        return no_errors

    def _check_asset_metadata(self, asset) -> bool:
        """Validate optional install metadata (mode/owner/group) formats."""
        no_errors = True
        mode = asset.get("mode")
        if "mode" in asset and not (
            isinstance(mode, str) and ASSET_MODE_RE.fullmatch(mode)
        ):
            no_errors = (
                self.logger.error(
                    f"Asset 'mode' must be an octal string like '0755'; got {mode!r}."
                )
                and no_errors
            )
        for field in ("owner", "group"):
            value = asset.get(field)
            if field in asset and not (
                isinstance(value, str) and ASSET_OWNER_RE.fullmatch(value)
            ):
                no_errors = (
                    self.logger.error(
                        f"Asset '{field}' must be a POSIX user/group name or a "
                        f"numeric id; got {value!r}."
                    )
                    and no_errors
                )
        return no_errors

    def _warn_asset_feature_version(self) -> None:
        """Warn when 2.7 asset features are used on an older declared version."""
        try:
            version = float(self.sm.system.get("spec_version"))
        except (TypeError, ValueError):
            return  # already reported by _validate_system
        if version < ASSET_FEATURE_MIN_VERSION:
            self.logger.warning(
                f"Asset uri/inline kinds and owner/group/mode/sha256 require "
                f"spec_version {ASSET_FEATURE_MIN_VERSION}; this spec declares "
                f"{version}. Update the spec version and upgrade nb-wrangler."
            )

    def _validate_system(self) -> bool:
        no_errors = True
        if "spec_version" not in self.sm.system:
            no_errors = self.logger.error(
                "Required field 'spec_version' of section 'system' is missing."
            )
        else:
            try:
                version = float(self.sm.system["spec_version"])
                if version < int(WRANGLER_SPEC_VERSION):
                    self.logger.warning(
                        f"Spec version {version} is deprecated. Consider updating to {WRANGLER_SPEC_VERSION}."
                    )
                elif version > WRANGLER_SPEC_VERSION:
                    self.logger.warning(
                        f"Spec version {version} is newer than supported "
                        f"{WRANGLER_SPEC_VERSION}. Some features may not be recognized."
                    )
            except (ValueError, TypeError):
                no_errors = self.logger.error("spec_version must be a float or number.")

        if "date_updated" not in self.sm.system:
            self.logger.debug(
                "Field 'date_updated' is missing from section 'system'. It will be added automatically on the next spec update."
            )

        if self.sm.archive_format not in VALID_ARCHIVE_FORMATS:
            self.logger.warning(
                f"Invalid .system.archive_format '{self.sm.archive_format}'. Possibly unsupported if not one of: {VALID_ARCHIVE_FORMATS}"
            )
        for key in self.sm.system:
            if key not in self.sm.ALLOWED_KEYWORDS["system"]:
                no_errors = self.logger.error(
                    f"Undefined keyword '{key}' in section 'system'."
                )
        return no_errors

    def _validate_spi_section(self) -> bool:
        """Validate spi section."""
        no_errors = True
        if "spi" not in self.sm._spec["system"]:
            return self.logger.error("Missing required section: spi")

        spi = self.sm._spec["system"]["spi"]
        for key in spi:
            if key not in self.sm.ALLOWED_KEYWORDS["system"]["spi"]:
                no_errors = self.logger.error(
                    f"Unknown keyword '{key}' in spi section."
                )
        for field in self.sm.REQUIRED_KEYWORDS["system"]["spi"]:
            if field not in spi:
                no_errors = self.logger.error(
                    f"Missing required field in spi section: {field}"
                )
        return no_errors

    def _validate_nb_wrangler_section(self) -> bool:
        """Validate nb-wrangler section."""
        no_errors = True
        if "nb-wrangler" not in self.sm._spec["system"]:
            return True

        nbw = self.sm._spec["system"]["nb-wrangler"]
        for key in nbw:
            if key not in self.sm.ALLOWED_KEYWORDS["system"]["nb-wrangler"]:
                no_errors = self.logger.error(
                    f"Unknown keyword '{key}' in nb-wrangler section."
                )
        for field in self.sm.REQUIRED_KEYWORDS["system"]["nb-wrangler"]:
            if field not in nbw:
                no_errors = self.logger.error(
                    f"Missing required field in nb-wrangler section: {field}"
                )
        return no_errors

    def _check_allowed_keywords(self, value, allowed, path_desc) -> bool:
        """Recursively check dict keys against an allow-list schema.

        ``allowed`` mirrors the shape of :data:`spec_manager._OVERRIDES_SCHEMA`: each key is a known
        keyword; the corresponding value is either ``None``/[] (scalar/list leaf — key membership only), or
        a dict describing permitted sub-keys (which are checked recursively). Only **key names** are validated
        here; override values themselves are intentionally not content-validated since overrides may be partial
        (e.g. overriding just `ref` for a repo is legitimate).

        Returns True if no unknown keywords were found beneath ``value``.
        """
        no_errors = True
        if not isinstance(value, dict) or allowed is None:
            # Leaf value (list/scalar override like extra_mamba_packages: [...]) — nothing to recurse.
            return no_errors
        for key in value:
            child_allowed = allowed.get(key)
            if key not in allowed:
                no_errors = self.logger.error(
                    f"Unknown keyword '{key}' under overrides section '{path_desc}'."
                )
            elif isinstance(child_allowed, dict):
                # Recurse into nested sub-block (e.g. system -> commands / spi / nb-wrangler).
                child_path = f"{path_desc}.{key}" if path_desc else key
                no_errors &= self._check_allowed_keywords(
                    value[key], child_allowed, child_path
                )
        return no_errors

    def _validate_dev_overrides_section(self) -> bool:
        """Validate keyword allow-listing within dev override sections (partial merges)."""
        no_errors = True
        for section_name in ("dev_overrides", "deactivated_dev_overrides"):
            # Direct access is fine: _validate_top_level_structure already ensured these are known keys.
            spec_section = getattr(self.sm, "_spec", {}).get(section_name)
            if not isinstance(spec_section, dict):
                continue  # section absent or empty -> nothing to validate (allowed for either override set).
            schema = self.sm.ALLOWED_KEYWORDS.get(section_name, {}) or {}
            no_errors &= self._check_allowed_keywords(
                spec_section, schema, f"{section_name}"
            )
        return no_errors

    # ------------------------ Chained specs (spec 2.6) ----------------------

    def _validate_chain_sections(self) -> bool:
        """Validate the chain sections introduced in spec 2.6.

        ``root_image`` marks a root (base) spec: its ultimate input is a
        digest-pinned generic OS image, everything above it is wrangler
        managed, and the built base image is fully reproducible. ``base``
        marks a base-derived spec: the build starts ``FROM`` the digest-pinned
        base image instance (authoritative) and records a pointer to the base
        spec (regeneration/audit). The two are mutually exclusive.
        """
        has_root = "root_image" in self.sm._spec
        has_base = "base" in self.sm._spec
        if not (has_root or has_base):
            return True
        no_errors = True
        if has_root and has_base:
            no_errors = (
                self.logger.error(
                    "Spec declares both 'root_image' and 'base'; a spec is "
                    "either a root (base) spec or a base-derived spec, never "
                    "both."
                )
                and no_errors
            )
        if has_root:
            no_errors = self._validate_root_image_section() and no_errors
        if has_base:
            no_errors = self._validate_base_section() and no_errors
        try:
            version = float(self.sm.system.get("spec_version"))
        except (TypeError, ValueError):
            version = None  # already reported by _validate_system
        if version is not None and version < CHAIN_SPEC_MIN_VERSION:
            self.logger.warning(
                f"Chainable spec sections require spec_version "
                f"{CHAIN_SPEC_MIN_VERSION}; this spec declares {version}. "
                "Update the spec version and upgrade nb-wrangler."
            )
        return no_errors

    def _check_pinned_image(self, block, desc) -> bool:
        """Common checks for a name+digest pinned image block."""
        no_errors = True
        if not isinstance(block, dict):
            return self.logger.error(f"'{desc}' must be a dictionary.")
        name = block.get("name")
        if not isinstance(name, str) or not name.strip():
            no_errors = (
                self.logger.error(f"'{desc}' requires an image 'name'.") and no_errors
            )
        digest = block.get("digest")
        if not isinstance(digest, str) or not IMAGE_DIGEST_RE.fullmatch(digest):
            no_errors = (
                self.logger.error(
                    f"'{desc}' requires a 'digest' of the form "
                    f"'sha256:<64 hex characters>'."
                )
                and no_errors
            )
        return no_errors

    def _check_unknown_keys(self, block, allowed, desc) -> bool:
        """Report any keys of a mapping block missing from its allow-list."""
        no_errors = True
        if not isinstance(block, dict):
            return no_errors
        for key in block:
            if key not in allowed:
                no_errors = (
                    self.logger.error(f"Unknown keyword '{key}' in {desc}.")
                    and no_errors
                )
        return no_errors

    def _validate_root_image_section(self) -> bool:
        """Validate the ``root_image`` section of a root (base) spec."""
        root_image = self.sm._spec.get("root_image")
        if not isinstance(root_image, dict):
            return self.logger.error("'root_image' must be a dictionary.")
        allowed = self.sm.ALLOWED_KEYWORDS["root_image"]
        no_errors = self._check_unknown_keys(root_image, allowed, "'root_image'")
        no_errors = self._check_pinned_image(root_image, "root_image") and no_errors
        micromamba = root_image.get("micromamba")
        if micromamba is not None:
            no_errors = (
                self._validate_root_image_micromamba(micromamba, allowed["micromamba"])
                and no_errors
            )
        return no_errors

    def _validate_root_image_micromamba(self, micromamba, allowed) -> bool:
        """Validate the optional pinned micromamba stage of a root image."""
        if not isinstance(micromamba, dict):
            return self.logger.error("'root_image.micromamba' must be a dictionary.")
        no_errors = self._check_unknown_keys(
            micromamba, allowed, "'root_image.micromamba'"
        )
        return (
            self._check_pinned_image(micromamba, "root_image.micromamba") and no_errors
        )

    def _validate_base_section(self) -> bool:
        """Validate the ``base`` section of a base-derived spec."""
        base = self.sm._spec.get("base")
        if not isinstance(base, dict):
            return self.logger.error("'base' must be a dictionary.")
        allowed = self.sm.ALLOWED_KEYWORDS["base"]
        no_errors = self._check_unknown_keys(base, allowed, "'base'")
        no_errors = (
            self._validate_base_spec(base.get("spec"), allowed["spec"]) and no_errors
        )
        no_errors = (
            self._validate_base_image(base.get("image"), allowed["image"]) and no_errors
        )
        return no_errors

    def _validate_base_spec(self, spec_block, allowed) -> bool:
        """Validate ``base.spec``: the regeneration pointer to the base spec."""
        if not isinstance(spec_block, dict):
            return self.logger.error(
                "'base' requires a 'spec' block (repo/ref/path) pointing at "
                "the base spec for regeneration."
            )
        no_errors = self._check_unknown_keys(spec_block, allowed, "'base.spec'")
        for field in ("repo", "path"):
            value = spec_block.get(field)
            if not isinstance(value, str) or not value.strip():
                no_errors = (
                    self.logger.error(f"'base.spec' requires '{field}'.") and no_errors
                )
        hash_value = spec_block.get("spec_sha256")
        if hash_value is not None and not (
            isinstance(hash_value, str) and SPEC_SHA256_RE.fullmatch(hash_value)
        ):
            no_errors = (
                self.logger.error(
                    "'base.spec.spec_sha256' must be 64 lowercase hex "
                    "characters (bare form, no 'sha256:' prefix)."
                )
                and no_errors
            )
        return no_errors

    def _validate_base_image(self, image_block, allowed) -> bool:
        """Validate ``base.image``: the authoritative pinned base instance."""
        if image_block is None:
            return self.logger.error(
                "'base' requires an 'image' block (name/digest); the "
                "digest-pinned image instance is the authoritative FROM."
            )
        no_errors = self._check_unknown_keys(image_block, allowed, "'base.image'")
        return self._check_pinned_image(image_block, "base.image") and no_errors
