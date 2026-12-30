import os
import re
import json
import copy
import tempfile
import datetime
from typing import Any, Optional
from pathlib import Path

from . import utils
from . import yaml_typed_values
from .logger import WranglerLoggable, get_configured_logger

from .config import WranglerConfigurable  # Import WranglerConfigurable
from .constants import DEFAULT_ARCHIVE_FORMAT
from .spec_validator import SpecValidator


def kernel_name_to_env_name(kernel_name: str | None) -> str | None:
    """Map a kernel name to its canonical conda/micromamba environment name.

    The 'python3' kernel and 'base' conda environment refer to the same
    thing, so 'python3' is mapped to 'base'.  All other names pass through
    unchanged.
    """
    if kernel_name in ["python", "python3"]:
        return "base"
    return kernel_name


def is_base_env_name(env_name: str | None) -> bool:
    """Return True if *env_name* refers to the base conda environment.

    Only 'base' is treated as an alias for the base environment. The
    'python3' and 'python' kernel names are handled by
    ``kernel_name_to_env_name`` which maps them to 'base' before they
    reach this function.
    """
    return env_name == "base"


# ---------------------------------------------------------------------------
# Canonical spec-hashing (single source of the spec_sha256 algorithm)
# ---------------------------------------------------------------------------


def _plain_data(value):
    """Convert *value* to plain Python structures.

    A JSON round-trip strips all ruamel comment/quote metadata (plus normalizes
    JSON-able scalars), so the result serializes identically no matter which
    dumps ran earlier in the process.  Falls back to a deep copy for values
    a JSON round-trip cannot express.
    """
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return copy.deepcopy(value)


def canonical_spec_sha256(spec: dict, inline_mamba_spec: dict | None = None) -> str:
    """THE canonical ``spec_sha256`` digest for a wrangler spec.

    Hashes a deterministic serialization: the spec (including any inline
    mamba document) converted to plain Python data with
    ``system.spec_sha256`` present-and-blank in the hashed text.  The digest
    is therefore independent of in-process dump history (ruamel comment
    state is a known source of order-dependent digests) and treats an
    absent ``spec_sha256`` key the same as a blank one.  Stamping
    (``SpecManager.add_sha256``) and validation (``SpecManager.validate_sha256``)
    both go through this single routine — see ``test_spec_hash_stable.py``.
    """
    document = _plain_data(spec)
    system = document.get("system")
    if isinstance(system, dict):
        system["spec_sha256"] = ""
    text = utils.yaml_dumps(document)
    if inline_mamba_spec is not None:
        text += "\n---\n" + utils.yaml_dumps(_plain_data(inline_mamba_spec))
    return utils.sha256_str(text)


def legacy_spec_sha256(source_text: str) -> str:
    """Legacy (pre-canonical, 0.9.x) digest from a spec file's own text.

    Hashes the file text with the ``spec_sha256`` value blanked: the way
    on-disk hashes were recorded before the canonical routine existed.
    Permanently accepted by validation (see ``SpecManager.validate_sha256``)
    and re-producible by stamping under ``--spec-legacy-sha256``.
    """
    blanked = re.sub(
        r"(?m)^(?P<i>\s*spec_sha256:).*$", lambda m: m.group("i") + " ''", source_text
    )
    return utils.sha256_str(blanked)


# Explicit steps which can mutate a spec, checkout, environment, or image.
# Read-only inspection/validation flags are deliberately absent.
_PRODUCTION_ACTION_FLAGS = frozenset(
    {
        "submit_for_build",
        "inject_spi",
        "spi_image_build",
        "spi_inject_reqs",
        "spi_prune_docker",
        "spi_run_lab",
        "spi_image_test",
        "spi_image_scan",
        "spec_update_hash",
        "spec_disable_dev_overrides",
        "spec_add",
        "spec_reset",
        "clone_repos",
        "packages_compile",
        "packages_install",
        "packages_uninstall",
        "env_init",
        "env_pack",
        "env_unpack",
        "env_delete",
        "env_archive_delete",
        "env_register",
        "env_unregister",
        "env_compact",
        "env_lock",
        "data_reset_spec",
        "data_collect",
        "data_download",
        "data_delete",
        "data_update",
        "data_unpack",
        "data_pack",
        "data_symlinks",
        "data_clean_symlinks",
        "delete_repos",
        "docker_pull",
        "test_all",
        "test_imports",
        "test_notebooks",
    }
)


_OVERRIDES_SCHEMA: dict[str, Any] = {
    "test_environment_vars": None,
    "repositories": ["url", "ref", "ignore"],
    "refdata_dependencies": ["install_files", "other_variables", "remote_data"],
    "environment_vars": None,
    # Assets overrides replace the whole list (full-replacement semantics,
    # like the package lists); the assets property already read them.
    "assets": None,
    "override_pip_versions": [],
    # Package-list overrides: when present under dev_overrides these *replace* the
    # top-level list entirely (full-replacement semantics). Whitelisted here so
    # validation accepts them and runtime properties read them via _overridden_list.
    "extra_mamba_packages": None,
    "common_mamba_packages": None,
    "extra_pip_packages": None,
    "common_pip_packages": None,
    "apt_packages": None,
    "system": {
        "commands": {"mamba": None, "pip": None, "favor": None},
        "spi": {"repo": None, "ref": None},
        "nb-wrangler": {"repo": None, "ref": None},
        "primary_repo": None,
        "date_updated": None,
    },
}


class SpecManager(
    WranglerLoggable, WranglerConfigurable
):  # Inherit from WranglerConfigurable
    """Manages specification loading, validation, access, and persistence."""

    def __init__(self):
        super().__init__()
        self._spec = {}
        self._is_validated = False
        self._source_file: Path = Path()
        self._initial_spec_sha256 = None
        self._baseline_content_fp: str | None = None
        self._referenced_base_spec = None

        self.validator = SpecValidator(self)

    def _production_action_requested(self) -> bool:
        """Return whether a workflow or explicit step was requested."""
        if self.config.workflows or self.config.repos_clean is not None:
            return True
        return any(
            getattr(self.config, flag, False) for flag in _PRODUCTION_ACTION_FLAGS
        )

    def _production_workflow_requested(self) -> bool:
        """Return whether the resolved workflow is production-oriented."""
        if (
            self.config.prod
            or self.config.submit_for_build
            or self.config.spi_image_build
        ):
            return True
        workflows = set(self.config.workflows or [])
        return bool(workflows - {"curation", "data_curation"})

    def _production_preflight_required(self) -> bool:
        """Whether the resolved mode and requested actions need provenance I/O."""
        if self.config.dev or not ({"root_image", "base"} & self._spec.keys()):
            return False
        return (
            self._production_action_requested()
            and self._production_workflow_requested()
        )

    def _get_dev_value(self, dev_path: list[str]) -> Any:
        """Walk a path into dev_overrides and return the value, or None."""
        if not (self.config.dev and "dev_overrides" in self._spec):
            return None
        current = self._spec["dev_overrides"]
        for key in dev_path:
            if not isinstance(current, dict):
                return None
            current = current.get(key)
            if current is None:
                return None
        return current

    def _merge_dev_dict(self, base: dict, dev_path: list[str]) -> dict:
        """Merge a dict from dev_overrides (accessed via dev_path) into base."""
        dev = self._get_dev_value(dev_path)
        if dev:
            merged = copy.deepcopy(base)
            merged.update(dev)
            return merged
        return base

    def _overridden_list(self, spec_key: str) -> list[str]:
        """Return a top-level package-list value replaced by its dev override.

        Full-replacement semantics: when in --dev mode and ``dev_overrides.<spec_key>``
        exists and is a list/tuple it **replaces** the base value entirely; otherwise
        falls through to the base spec value. No append/dedupe performed.
        """
        if (dev := self._get_dev_value([spec_key])) is not None:
            return list(dev)
        return list(self._spec.get(spec_key) or [])

    # ---------------------------- Image header properties -------------------
    @property
    def header(self):
        return self._spec["image_spec_header"]

    @property
    def deployment_name(self) -> str:
        """If omitted in image_header, deployment_name defaults to 'wrangler'
        which is the universal deployment for modern wrangler builds where the
        wrangler spec defines more-or-less everything.
        """
        return self.header.get("deployment_name", "wrangler")

    @property
    def kernel_name(self) -> str | None:  # also environment_name / env_name
        if "kernel_name" in self.header:
            return self.header.get("kernel_name")
        elif self.inline_mamba_spec:
            return self.inline_mamba_spec.get("name")
        elif self.environment_spec:
            # Check if already compiled and stored in output
            if output_kernel_name := self.get_output_data("kernel_name"):
                return output_kernel_name
            raise AttributeError(
                "`kernel_name` cannot be determined from an external spec until it has been fetched and parsed by the compiler."
            )
        return None

    @property
    def environment_name(self) -> str | None:
        """The conda/micromamba environment name used for environment operations.

        Priority chain:
        1. Explicit ``environment_name`` in the spec header (trumps everything).
        2. ``kernel_name`` with the ``python3`` -> ``base`` mapping applied.
        3. Fallback to ``image_name`` when ``kernel_name`` is unspecified.
        """
        header_env = self.header.get("environment_name")
        if header_env is not None:
            return header_env
        return kernel_name_to_env_name(self.kernel_name) or self.image_name

    def get_resolved_kernel_name(self) -> str | None:
        """Get the most reliable kernel name available.

        Returns the compiled kernel name if available, otherwise falls back to
        the kernel_name stored in spec output, otherwise the kernel_name from
        the spec header / inline mamba spec.
        """
        return self.get_output_data("kernel_name") or self.kernel_name

    def get_resolved_environment_name(self) -> str | None:
        """Get the most reliable environment name available.

        An explicit header ``environment_name`` always wins. Otherwise use the
        resolved kernel name with the python3-to-base mapping, falling back to
        ``image_name`` when no kernel name is available.
        """
        header_env = self.header.get("environment_name")
        if header_env is not None:
            return header_env
        return (
            kernel_name_to_env_name(self.get_resolved_kernel_name()) or self.image_name
        )

    @property
    def display_name(self) -> str | None:  # readable name in lab menu
        return self.header.get("display_name", self.kernel_name)

    @property
    def image_name(self) -> str:
        return self.header["image_name"]

    @property
    def spec_id(self) -> str | None:
        return self.sha256[:6] if self.sha256 is not None else None

    @property
    def description(self) -> str:
        return self.header["description"]

    @property
    def python_version(self) -> str | None:
        # This property is only valid in "simple" mode.
        if self.inline_mamba_spec or self.environment_spec:
            return None
        return self.header.get("python_version")

    # ---------------------------- Repository properties ---------------------
    @property
    def repositories(self) -> dict[str, Any]:
        """Return repositories, applying dev_overrides if enabled."""
        base_repos = self._spec.get("repositories") or {}
        if self.config.dev and "dev_overrides" in self._spec:
            dev_repos = self._spec["dev_overrides"].get("repositories") or {}
            # Merge dev_repos into base_repos, overwriting if keys conflict
            merged_repos = copy.deepcopy(base_repos)
            for repo_name, dev_repo_config in dev_repos.items():
                if repo_name in merged_repos:
                    # Merge individual fields, dev_repo_config takes precedence
                    merged_repos[repo_name].update(dev_repo_config)
                else:
                    # Add new dev_override repositories
                    merged_repos[repo_name] = dev_repo_config
            return merged_repos
        return base_repos

    def dev_overrides_exist(self) -> bool:
        """Check if the 'dev_overrides' section exists in the spec."""
        return "dev_overrides" in self._spec

    @property
    def dev_overrides_repositories(self) -> dict[str, Any]:
        """Return only the repositories that are defined in dev_overrides."""
        return self._spec.get("dev_overrides", {}).get("repositories") or {}

    def contribution_ignored(self, repo_name: str, kind: str) -> bool:
        """True when repo ``ignore`` lists contribution class *kind*.

        The ``repositories`` property (dev overrides already merged) is the
        source of truth; an absent or empty ``ignore`` collects every class,
        preserving pre-2.4 behavior.
        """
        return kind in (self.repositories.get(repo_name, {}).get("ignore") or [])

    # ---------------------------- Notebook properties -----------------------
    @property
    def notebook_selections(self) -> dict[str, Any]:
        return self._spec.get("selected_notebooks") or {}

    # ---------------------------- Chain properties ------------------------
    @property
    def root_image(self) -> dict[str, Any] | None:
        """Root (base) spec marker: the digest-pinned OS image (plus optional
        digest-pinned micromamba stage) that is the ultimate build input of a
        fully locked, wrangler-built base image. Mutually exclusive with
        ``base``; presence of either section gates chain validation (2.6)."""
        return self._spec.get("root_image")

    @property
    def base(self) -> dict[str, Any] | None:
        """Base-derived spec marker: a pointer to the base wrangler spec
        (regeneration/audit path) plus the digest-pinned base image instance
        (authoritative build input). Mutually exclusive with ``root_image``."""
        return self._spec.get("base")

    @property
    def base_image_ref(self) -> str | None:
        """Authoritative ``name@digest`` FROM reference for base-derived specs.

        The digest pins the exact base image instance the mission image must
        be built upon; ``base.spec`` only records how that image was built.
        """
        image = (self.base or {}).get("image") or {}
        name, digest = image.get("name"), image.get("digest")
        if name and digest:
            return f"{name}@{digest}"
        return None

    def _validate_chain_provenance(
        self, repo_manager=None, registry_manager=None
    ) -> bool:
        """Run production-only chain checks, including referenced inputs."""
        if self.config.dev or not ({"root_image", "base"} & self._spec.keys()):
            return True
        if not self.validator._validate_production():
            return False
        if not self.base:
            return True
        if not getattr(
            self.config, "spec_ignore_hash", False
        ) and not self.validate_sha256(
            defer_repair=getattr(self.config, "spec_update_hash", False)
        ):
            return False
        return self._validate_referenced_base(repo_manager, registry_manager)

    def _referenced_base_checkout(self, block, repo_manager) -> Path | None:
        """Check out and validate the exact base repository before reading it."""
        self._validate_referenced_spec_path_name(block["path"])
        states = repo_manager.setup_repos(
            [block["repo"]],
            floating_mode=False,
            repo_refs={block["repo"]: block["ref"]},
        )
        actual = states.get(block["repo"])
        if not actual or actual.lower() != block["ref"].lower():
            self.logger.error(
                "Referenced base repository HEAD does not match base.spec.ref."
            )
            return None
        repo_path = Path(repo_manager.get_repo_path(block["repo"]))
        if not repo_manager.is_clean(repo_path):
            self.logger.error("Referenced base repository checkout is not clean.")
            return None
        return self._safe_referenced_spec_path(repo_path, block["path"])

    def _load_referenced_base_spec(self, base_path: Path):
        """Load a referenced base and require the root-spec shape."""
        base_sm = SpecManager()
        if not base_sm.load_spec(base_path):
            return None
        if not base_sm.validator._validate_schema():
            return None
        if not base_sm.root_image or base_sm.base:
            self.logger.error("The referenced base spec must be a root_image spec.")
            return None
        return base_sm

    def _validate_referenced_base_content(self, base_sm, expected: str) -> bool:
        """Verify base production inputs, hashes, and mission separation."""
        if not base_sm.validator._validate_production():
            return False
        if base_sm.system.get("spec_sha256") and not base_sm.validate_sha256():
            return False
        actual_hash = canonical_spec_sha256(base_sm._spec, base_sm.inline_mamba_spec)
        if actual_hash != expected:
            self.logger.error(
                "Referenced base spec hash does not match base.spec.spec_sha256."
            )
            return False
        return self.validator._validate_mission_separation(base_sm)

    def _verify_referenced_base_image(self, registry_manager) -> bool:
        """Verify the authoritative base image without exposing input values."""
        try:
            if registry_manager is None:
                from .registry import RegistryManager

                registry_manager = RegistryManager()
            base = self.base
            if not isinstance(base, dict):
                return self.logger.error("Base image pointer is incomplete.")
            image = base.get("image") or {}
            if not isinstance(image, dict) or not image.get("digest"):
                return self.logger.error("Base image pointer is incomplete.")
            return registry_manager._verify_image_digest(
                self.base_image_ref, image["digest"]
            )
        except Exception:
            return self.logger.error("Failed to verify the pinned base image.")

    def _referenced_base_block(self):
        """Return a complete base-spec pointer, or log why it is unusable."""
        base = self.base
        block = base.get("spec") if isinstance(base, dict) else {}
        if not isinstance(block, dict) or not all(
            block.get(field) for field in ("repo", "ref", "path", "spec_sha256")
        ):
            self.logger.error("Referenced base spec pointer is incomplete.")
            return None
        return block

    def _load_and_validate_referenced_base(self, repo_manager, block):
        """Load and verify a base spec, returning None on any failed gate."""
        base_path = self._referenced_base_checkout(block, repo_manager)
        if base_path is None:
            return None
        base_sm = self._load_referenced_base_spec(base_path)
        if base_sm is None:
            return None
        if not self._validate_referenced_base_content(base_sm, block["spec_sha256"]):
            return None
        return base_sm

    def _validate_referenced_base(self, repo_manager, registry_manager) -> bool:
        """Load the pinned base spec and verify its relationship to this mission."""
        block = self._referenced_base_block()
        if block is None:
            return False
        if repo_manager is None:
            from .repository import RepositoryManager

            repo_manager = RepositoryManager(self.config.repos_dir)
        try:
            base_sm = self._load_and_validate_referenced_base(repo_manager, block)
        except Exception:
            # Do not print repository URLs, file contents, or other potentially
            # sensitive values while reporting a failed provenance check.
            return self.logger.error("Failed to load the referenced base spec.")
        if base_sm is None or not self._verify_referenced_base_image(registry_manager):
            return False
        self._referenced_base_spec = base_sm
        return True

    @staticmethod
    def _referenced_path_has_sensitive_part(parts) -> bool:
        """Return whether a path contains a sensitive file or directory name."""
        sensitive_dirs = {".git", ".ssh", "credentials", "secret", "secrets", "private"}
        sensitive_files = {
            ".env",
            ".env.yaml",
            ".env.yml",
            "credentials.yaml",
            "credentials.yml",
            "secret.yaml",
            "secret.yml",
            "secrets.yaml",
            "secrets.yml",
            "private.yaml",
            "private.yml",
        }
        for part in parts:
            name = part.lower()
            if (
                name in sensitive_dirs
                or name in sensitive_files
                or name.startswith(".env")
                or name.startswith(("id_rsa", "id_ed25519"))
            ):
                return True
        return False

    @classmethod
    def _validate_referenced_spec_path_name(cls, relative: str) -> Path:
        """Validate a referenced YAML path without touching the filesystem."""
        path = Path(relative)
        if (
            path.is_absolute()
            or ".." in path.parts
            or path.suffix not in {".yaml", ".yml"}
            or cls._referenced_path_has_sensitive_part(path.parts)
        ):
            raise ValueError("Unsafe referenced spec path")
        return path

    @classmethod
    def _safe_referenced_spec_path(cls, repo_path: Path, relative: str) -> Path:
        """Resolve a YAML spec below *repo_path*, rejecting unsafe paths."""
        path = cls._validate_referenced_spec_path_name(relative)
        root = Path(repo_path).resolve()
        candidate = (root / path).resolve()
        try:
            resolved_relative = candidate.relative_to(root)
        except ValueError:
            raise ValueError("Unsafe referenced spec path") from None
        if cls._referenced_path_has_sensitive_part(resolved_relative.parts):
            raise ValueError("Unsafe referenced spec path")
        if not candidate.is_file():
            raise FileNotFoundError("Referenced base spec does not exist")
        return candidate

    # ---------------------------- Refdata properties ------------------------
    @property
    def refdata_dependencies(self) -> dict[str, Any] | None:
        """Return refdata_dependencies, applying dev_overrides if enabled."""
        base_refdata = self._spec.get("refdata_dependencies")
        if self.config.dev and "dev_overrides" in self._spec:
            dev_refdata = self._spec["dev_overrides"].get("refdata_dependencies")
            if dev_refdata:
                merged = copy.deepcopy(base_refdata) if base_refdata else {}
                for key in ["install_files", "other_variables"]:
                    if key in dev_refdata:
                        if key not in merged or not isinstance(merged[key], dict):
                            merged[key] = {}
                        merged[key].update(dev_refdata[key])
                return merged
        return base_refdata

    # ---------------------------- Environment properties --------------------
    @property
    def environment_vars(self) -> dict[str, str] | None:
        """Return environment_vars, applying dev_overrides if enabled."""
        return self._merge_dev_dict(
            self._spec.get("environment_vars") or {}, ["environment_vars"]
        )

    @property
    def test_env_vars(self) -> dict[str, str] | None:
        """Return test_environment_vars, applying dev_overrides if enabled.

        Only active during testing. These do not apply in production curation workflows.
        """
        return self._merge_dev_dict(
            self._spec.get("test_environment_vars") or {}, ["test_environment_vars"]
        )

    # ---------------------------- Package properties ------------------------
    @property
    def extra_mamba_packages(self) -> list[str]:
        return self._overridden_list("extra_mamba_packages")

    @property
    def common_mamba_packages(self) -> list[str]:
        return self._overridden_list("common_mamba_packages")

    @property
    def extra_pip_packages(self) -> list[str]:
        return self._overridden_list("extra_pip_packages")

    @property
    def common_pip_packages(self) -> list[str]:
        return self._overridden_list("common_pip_packages")

    @property
    def apt_packages(self) -> list[str]:
        return self._overridden_list("apt_packages")

    @property
    def has_apt_packages(self) -> bool:
        return "apt_packages" in self._spec

    @property
    def dockerfile_aux_sh(self) -> str | None:
        return self._spec.get("dockerfile_aux_sh")

    @property
    def override_pip_versions(self) -> list[str]:
        return list(self._spec.get("override_pip_versions") or [])

    @property
    def environment_spec(self) -> dict[str, Any] | None:
        return self._spec.get("environment_spec")

    # ---------------------------- Asset properties --------------------------
    @staticmethod
    def flatten_asset_entries(assets: list[dict]) -> list[dict[str, Any]]:
        """Normalize asset entries into a flat list of dictionaries.

        Supports two syntaxes:
          1) Old/flat format: each item is a dict with repo/ref/source/destination keys.
             Example: [{"repo": "...", "ref": "main", "source": "/a/", "destination": "/b"}]

          2) New/grouped format: items share common repo/ref via an 'items' list.
             Example: [
               {"repo": "...", "ref": "main",
                "items": [{"source": "/x/", "destination": "/y/"}, ...]}
             ]

        Returns a flat list where each entry contains at least `repo`, `ref`, `source`, and `destination`.
        """
        if not assets:
            return []

        flat = []
        for entry in assets:
            items_list = entry.get("items")
            repo_url = entry.get("repo", "")
            ref_val = entry.get("ref")

            # New grouped syntax: expand 'items' list with inherited metadata
            if isinstance(items_list, list):
                # Handle empty items list - skip entirely (this was the bug)
                if len(items_list) == 0:
                    continue

                for item in items_list:
                    flat_asset: dict[str, Any] = {"repo": repo_url, "ref": ref_val}
                    if isinstance(item, dict):
                        # Item-level keys override inherited ones (source/destination/etc.)
                        flat_asset.update(item)
                    else:
                        log = get_configured_logger()
                        log.warning(
                            f"Skipping non-dict item in grouped asset entry with repo={repo_url}"
                        )
                        continue
                    flat.append(flat_asset)

            # Old flat syntax or single-entry without 'items' key
            elif isinstance(entry, dict):
                flat.append(dict(entry))  # shallow copy to avoid mutation issues

        return flat

    @property
    def assets(self) -> list[dict[str, Any]]:
        """Return a normalized (flattened) list of asset definitions from the spec.

        Each returned dictionary contains keys such as repo, ref, source, destination,
        and optionally contents_only. Supports both old flat syntax and new grouped
        syntax with 'items'. Returns an empty list if no assets are defined.

        The normalization step ensures backward compatibility: downstream consumers like
        injector.py receive a consistent flat structure regardless of how the YAML was authored.
        """
        raw_assets: list[dict[str, Any]] = []

        # Check dev_overrides first when in dev mode
        if self.config.dev and "dev_overrides" in self._spec:
            if "assets" in self._spec["dev_overrides"]:
                raw_assets = self._spec["dev_overrides"]["assets"] or []

        # Fall back to main spec assets section
        if not raw_assets:
            raw_assets = self._spec.get("assets") or []

        return self.flatten_asset_entries(raw_assets)

    # ---------------------------- System properties -------------------------
    @property
    def system(self) -> dict[str, Any]:
        return self._spec["system"]

    @property
    def spi(self) -> dict[str, str]:
        return self._merge_dev_dict(self.system.get("spi") or {}, ["system", "spi"])

    @property
    def nb_wrangler(self) -> dict[str, str]:
        return self._merge_dev_dict(
            self.system.get("nb-wrangler") or {}, ["system", "nb-wrangler"]
        )

    @property
    def commands(self) -> dict[str, Any]:
        """Return the system.commands section of the spec."""
        return self._spec.get("system", {}).get("commands") or {}

    @property
    def favor(self) -> str | None:
        """Return the 'favor' value from system.commands (environment or cli)."""
        return self.commands.get("favor")

    @property
    def primary_repo(self) -> str | None:
        """Get the primary repository for this spec, if defined."""
        base_primary = self.system.get("primary_repo")
        dev_primary = self._get_dev_value(["system", "primary_repo"])
        return dev_primary if dev_primary else base_primary

    # ---------------------------- Naming properties -------------------------
    @property
    def moniker(self) -> str:
        """Get a filesystem-safe version of the image name."""
        assert re.match(
            r"[a-zA-Z0-9\-_][a-zA-Z0-9\-_\.]{1,128}", self.image_name
        ), "Invalid characters in image_name,  onlow letters, numbers, dashes, underscores, and dots are allowed, and it must be 1-255 characters long.  No leading dots."
        return self.image_name.replace(" ", "-")  # + "-" + self.kernel_name

    @property
    def spec_iteration(self) -> str:
        """Determine the spec iteration (dev or prod) based on the presence of dev_overrides and the config."""
        if not self.config.dev:
            return "prod"
        # If dev mode is enabled and dev_overrides exists with any content, it's a dev iteration
        if "dev_overrides" in self._spec and self._spec["dev_overrides"]:
            return "dev"
        return "prod"

    @property
    def valid_range(self) -> str:
        """Get a human-readable valid date range string based on the spec header."""
        if valid_on_raw := self.header.get("valid_on"):
            valid_on = yaml_typed_values.normalize_value(valid_on_raw)
        else:
            valid_on = "undef"
        if expires_on_raw := self.header.get("expires_on"):
            expires_on = yaml_typed_values.normalize_value(expires_on_raw)
        else:
            expires_on = "undef"
        return valid_on.replace("-", "") + "-" + expires_on.replace("-", "")

    @property
    def artifact_name(self) -> str:
        """Generate a name suitable for referring to an archived spec or image given additional descorators."""
        name_parts = [self.moniker, self.spec_iteration, self.valid_range]
        return "_".join(name_parts)

    @property
    def spec_name(self) -> str:
        """Generate a name (Notebook Spec) for the spec archive Docker export file."""
        return "nbs_" + self.artifact_name

    @property
    def spi_image_name(self) -> str:
        """Generate a name for the SPI Docker image built from this spec."""
        return "nbw_" + self.artifact_name

    @property
    def spec_file(self) -> Path:
        return self._source_file

    @property
    def shelf_name(self) -> str:
        """Directory name where persistent code/data/archives are stored.

        Priority chain:
        1. Explicit ``shelf_name`` in the spec header (trumps everything).
        2. ``moniker`` (filesystem-safe ``image_name``) — the historical
           pantry layout.  Must not default to ``environment_name``:
           existing pantries key shelves by moniker, and env names like
           ``base`` (from a ``python3`` kernel) are shared across
           environments and would collide and orphan legacy shelves.

        Deliberately never touches ``kernel_name``/``environment_name`` so
        external-spec specs resolve a shelf before their environment spec
        has been compiled (which would raise).
        """
        header_shelf = self.header.get("shelf_name")
        if header_shelf is not None:
            return header_shelf
        return self.moniker

    @property
    def archive_format(self) -> str:
        """Get the default archival format for the environment's binaries."""
        # Return default if not specified
        arch_format = self.system.get("archive_format")
        if arch_format:
            self.logger.debug("Using spec'ed archive format", arch_format)
        else:
            arch_format = DEFAULT_ARCHIVE_FORMAT
            self.logger.debug(
                "No archive format in spec, assuming default format", arch_format
            )
        return arch_format

    # ----------------- functional access to output section ----------------

    def get_output_data(self, key: str, default: Any = None) -> Any:
        """Get data from the output section of the spec."""
        return self._spec.get("out", {}).get(key, default)

    def get_outputs(self, *output_names: str) -> list[Any] | Any:
        """Get the named fields from the spec output section.

        Args:
            output_names: Names of output fields to retrieve from the 'out' section.

        Returns:
            A single value if one name is provided, otherwise a list of values
            in the order requested.

        Raises:
            RuntimeError: If the output section is missing or a requested field
                is not found.
        """
        self.logger.debug("Retrieving prior outputs from spec:", output_names)
        if "out" not in self._spec:
            raise RuntimeError(
                f"No output section found.   Output values for {output_names} must already be in the spec."
            )
        output_values = []
        for output_name in output_names:
            output_value = self.get_output_data(output_name)
            if output_value is not None:
                output_values.append(output_value)
            else:
                raise RuntimeError(
                    f"Missing output field '{output_name}' needs to be computed earlier or already in the spec."
                )
        if len(output_values) > 1:
            return output_values
        elif len(output_values) == 1:
            return output_values[0]
        else:
            raise RuntimeError(f"No output values were found for '{output_names}'.")

    def outputs_exist(self, *output_names: str) -> bool:
        """Check if all specified outputs exist in the spec already."""
        return "out" in self._spec and all(
            name in self._spec["out"] for name in output_names
        )

    def files_exist(self, *filepaths: str | Path) -> bool:
        """Check if all specified files exist in the filesystem."""
        return all(Path(filepath).exists() for filepath in filepaths)

    # Raw read/write access for backward compatibility or special cases
    def to_dict(self) -> dict[str, Any]:
        """Return the raw spec dictionary."""
        return copy.deepcopy(self._spec)

    def to_string(self) -> str:
        output_str = utils.yaml_dumps(self._spec)
        if hasattr(self, "inline_mamba_spec") and self.inline_mamba_spec is not None:
            output_str += "\n---\n" + utils.yaml_dumps(self.inline_mamba_spec)
        return output_str

    # ----------------------------- load, save, outputs  ---------------------------

    @classmethod
    def load_and_validate(
        cls,
        spec_file: str,
    ) -> Optional["SpecManager"]:
        """Factory method to load and validate a spec file."""
        manager = cls()
        if manager.load_spec(spec_file) and manager.validate():
            # stash the unchecked initial checksum to check later
            # to ensure readonly workflows do not change it.
            # if the unchecked value starts out bad, that should
            # be detected or ignored before it is used.
            manager._initial_spec_sha256 = manager.sha256
            return manager
        else:
            manager.logger.error("Failed to load and validate", spec_file)
            return None

    def load_spec(self, spec_file: str | Path) -> bool:
        """Load YAML specification file. Handles multi-document YAML for inline mamba specs."""
        try:
            self._source_file = Path(spec_file)
            with self._source_file.open("r") as f:
                docs = list(utils.get_yaml().load_all(f))
            self._spec = docs[0]
            yaml_typed_values.normalize_value(self._spec)
            if len(docs) > 1:
                self.inline_mamba_spec = docs[1]
                self.logger.debug("Found inline mamba spec (second YAML document).")
            else:
                self.inline_mamba_spec = None
            self.logger.debug(f"Loaded spec from {str(spec_file)}.")
            self._baseline_content_fp = self._content_fp()
            return True
        except Exception as e:
            return self.logger.exception(e, f"Failed to load YAML spec: {e}")

    def set_output_data(self, key: str, value: Any) -> None:
        """set data in the output section."""
        if "out" not in self._spec:
            self._spec["out"] = dict()
        self._spec["out"][key] = value
        self.logger.debug(f"setting output data: {key} -> {value}")

    # -------------------------------- saving & resetting spec -------------------------------

    def output_spec(self, output_dir: Path | str) -> Path:
        """The output path for the spec file."""
        if self._source_file is None:
            raise RuntimeError("No source file loaded")
        return Path(output_dir) / self._source_file.name

    def save_spec(self, output_dir: Path | str, add_sha256: bool = False) -> bool:
        """Keeping the original name,  save the spec at a new location, optionally
        updating the sha256 sum.
        """
        output_filepath = self.output_spec(output_dir)
        return self.save_spec_as(output_filepath, add_sha256=add_sha256)

    def _content_fp(self) -> str:
        """Fingerprint of the spec ignoring ``date_updated`` and ``spec_sha256``.

        Temporarily blanks those two fields, hashes the serialized spec, then
        restores them via ``finally``.  This is the "content" used to detect a
        real change (stable across date/hash refreshes).  Specs without a
        ``system`` section are hashed unmodified.

        NOTE: the pop/re-insert also normalizes the live key order to
        ``date_updated`` before ``spec_sha256``.  That side effect is load-
        bearing: every digest stamped since the canonical routine existed was
        computed over this normalized order (the shipped sample-specs prove
        it), and the canonical digest is key-order-sensitive.  Do not make
        this non-mutating without re-stamping every existing spec.
        """
        system = self._spec.get("system")
        if not isinstance(system, dict):
            return utils.sha256_str(self.to_string())
        date_present = "date_updated" in system
        hash_present = "spec_sha256" in system
        orig_date = system.get("date_updated")
        orig_hash = system.get("spec_sha256")
        system.pop("date_updated", None)
        system.pop("spec_sha256", None)
        try:
            return utils.sha256_str(self.to_string())
        finally:
            if date_present:
                system["date_updated"] = orig_date
            if hash_present:
                system["spec_sha256"] = orig_hash

    def _content_changed(self) -> bool:
        """True when actual content differs from the loaded source baseline."""
        if self._baseline_content_fp is None:
            return True
        return self._content_fp() != self._baseline_content_fp

    def _stored_hash_is_valid(self) -> bool:
        """True when the stored ``spec_sha256`` matches the canonical digest or
        the legacy (pre-canonical, file-derived) digest.

        Accepting both digests is permanent by design: specs stamped under
        either algorithm stay validatable by this code, while the active
        hash mode (``--spec-legacy-sha256`` or not) decides which digest
        future stamps produce.

        Non-mutating counterpart of ``validate_sha256`` (which reports rather
        than re-stamps); specs without any stored hash return False.
        """
        system = self._spec.get("system")
        if not isinstance(system, dict):
            return False
        stored = system.get("spec_sha256")
        if not stored:
            return False
        if stored == canonical_spec_sha256(self._spec, self.inline_mamba_spec):
            return True
        legacy = self._legacy_file_hash()
        return legacy is not None and stored == legacy

    def _legacy_digest(self) -> str:
        """Digest exactly as releases before the canonical routine computed
        ``spec_sha256``: the in-memory spec with the hash field blanked,
        serialized through the round-trip dumper (comments and scalar styles
        preserved; inline mamba document appended), then hashed.  Byte-exact
        replica of 0.9.x ``add_sha256``.
        """
        system = self._spec.get("system")
        if not isinstance(system, dict):
            return utils.sha256_str(self.to_string())
        had_hash = "spec_sha256" in system
        orig_hash = system.get("spec_sha256")
        system["spec_sha256"] = ""
        try:
            digest = utils.sha256_str(self.to_string())
        finally:
            if had_hash:
                system["spec_sha256"] = orig_hash
            else:
                system.pop("spec_sha256")
        return digest

    def _stored_matches_active_mode(self) -> bool:
        """True when the stored hash equals the digest the active hash mode
        produces for the current content.

        Validation accepts both digests permanently; this is what drives
        re-stamping: a spec carrying a digest from the other algorithm is
        'stale' for an ``add_sha256`` save, so ``--spec-update`` converts it
        to the mode the selected consumers (older releases under
        ``--spec-legacy-sha256``) can validate.
        """
        stored = self.system.get("spec_sha256")
        if not stored:
            return False
        active = (
            self._legacy_digest()
            if self.config.spec_legacy_hash
            else canonical_spec_sha256(self._spec, self.inline_mamba_spec)
        )
        return stored == active

    def _readonly_source_write(self, output_path: Path | str) -> bool:
        """True when output_path is the loaded source spec file itself."""
        if not self._source_file:
            return False
        return Path(output_path).resolve() == self._source_file.resolve()

    def _update_meta(self, add_sha256: bool) -> None:
        """Refresh date/hash metadata after a real content change."""
        self.refresh_date_updated()
        if add_sha256:
            hash = self.add_sha256()
            self.logger.debug(f"Setting spec_sha256 to {hash}.")
        else:
            self.system.pop("spec_sha256", None)
            self.logger.debug(
                "Not updating spec_sha256 sum; Removing potentially outdated sum."
            )

    def _strip_unverifiable_hash(self) -> None:
        """Remove a stored ``spec_sha256`` that verifies under neither digest.

        Called before writing a *copy*: an installed copy must carry either a
        hash that validates or no hash at all, so a stale digest from the
        source never propagates into a false integrity failure later.
        """
        system = self._spec.get("system")
        if isinstance(system, dict) and system.pop("spec_sha256", None) is not None:
            self.logger.debug(
                "Stored spec_sha256 is unverifiable; removed it from the copy."
            )

    def _write_spec(self, output_path: Path | str) -> None:
        """Atomically write the current serialized spec to output_path.

        Writes to a temp file in the destination directory, then
        ``os.replace``s it into place: a crash mid-save can never truncate or
        delete the spec, and an existing file's permissions are carried over.
        """
        output_path = Path(output_path)
        self.logger.debug(f"Writing spec to {output_path}.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        existing_mode = output_path.stat().st_mode if output_path.exists() else None
        fd, tmp_name = tempfile.mkstemp(
            dir=str(output_path.parent),
            prefix=f".{output_path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(self.to_string())
            tmp_path.chmod(existing_mode if existing_mode is not None else 0o644)
            os.replace(tmp_path, output_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        self.logger.debug(f"Spec file saved to {output_path}.")

    def save_spec_as(
        self, output_filepath: Path | str, add_sha256: bool = False
    ) -> bool:
        """Save the current YAML spec to a file.

        ``system.date_updated`` changes only when the actual content changes.
        Validation permanently accepts both digests (canonical and legacy),
        so an unchanged save to the source is a byte-for-byte no-op and an
        unchanged copy with a verifiable hash is re-serialized as-is, hash
        and date preserved.  When ``add_sha256`` is requested (e.g.
        ``--spec-update``/``--spec-update-hash``), a hash that is missing or
        does not equal the digest of the active hash mode (canonical, or
        legacy under ``--spec-legacy-sha256``) is (re)stamped.  A copy never
        carries an unverifiable hash forward: with ``add_sha256`` it is
        repaired instead; without it the hash line is dropped from the copy
        only — the source is never mutated for cleanliness.  With
        ``--spec-readonly``, any save that would change the source (content
        change or requested repair) is refused (error + abort).
        """
        self.logger.debug(f"Saving spec file to {output_filepath}.")
        try:
            output_path = Path(output_filepath)
            is_source = self._readonly_source_write(output_path)
            content_changed = self._content_changed()
            stale = not self._stored_hash_is_valid()
            repair = add_sha256 and not self._stored_matches_active_mode()
            strip = (not add_sha256) and stale and (not is_source)
            if (content_changed or repair) and is_source and self.config.spec_readonly:
                return self.logger.error(
                    "--spec-readonly: refusing to modify source spec "
                    f"{self._source_file} (content_changed={content_changed}, "
                    f"hash_repair={repair})."
                )
            if content_changed:
                self._update_meta(add_sha256)
            elif repair:
                hash = self.add_sha256()
                self.logger.debug(f"Repairing stale spec_sha256 to {hash}.")
            elif strip:
                self._strip_unverifiable_hash()
            if is_source and not (content_changed or repair):
                self.logger.debug(
                    f"Spec content unchanged; source {self._source_file} "
                    "left untouched."
                )
            else:
                self._write_spec(output_path)
                if is_source and (content_changed or repair):
                    self._baseline_content_fp = self._content_fp()
            return True
        except Exception as e:
            return self.logger.exception(
                e, f"Error saving YAML spec file to {output_filepath}: {e}"
            )

    def revise_and_save(
        self,
        output_dir: Path | str,
        add_sha256: bool = False,
        **additional_outputs,
    ) -> bool:
        """Update spec with computed outputs and save to file."""
        try:
            self.logger.info(f"Revising spec file {self._source_file}.")
            for key, value in additional_outputs.items():
                self.set_output_data(key, value)
            return self.save_spec(output_dir, add_sha256=add_sha256)
        except Exception as e:
            return self.logger.exception(e, f"Error revising spec file: {e}")

    def _reset_and_save(self, pop_out_data: bool = False) -> bool:
        """Helper: clear spec data, remove sha256, validate, and save to source."""
        self.logger.debug("Resetting spec file.")
        if pop_out_data:
            out = self._spec.pop("out", None)
            if out:
                data = out.pop("data", None)
                if data:
                    self._spec["out"] = dict(data=data)
        else:
            self._spec.get("out", {}).pop("data", None)

        self.system.pop("spec_sha256", None)

        if not self.validate():
            return self.logger.error("Spec did not validate following reset.")
        if not self.save_spec_as(self._source_file):
            return self.logger.error("Spec save to %s failed...", self._source_file)
        return True

    def reset_spec(self) -> bool:
        """Delete the output field of the spec and make sure the source file reflects it."""
        return self._reset_and_save(pop_out_data=True)

    def data_reset_spec(self) -> bool:
        """Delete only the 'data' output field of the spec and make sure the source file reflects it."""
        return self._reset_and_save(pop_out_data=False)

    def spec_disable_dev_overrides(self) -> bool:
        """Deactivate the 'dev_overrides' section from the spec file."""
        if "dev_overrides" in self._spec:
            self.logger.info("Deactivating 'dev_overrides' section of spec.")
            overrides = self._spec.pop("dev_overrides")
            self._spec["deactivated_dev_overrides"] = overrides
            return self.save_spec_as(self._source_file, add_sha256=True)
        return self.logger.info("No 'dev_overrides' section found to deactivate.")

    # ---------------------------- hashes, crypto ----------------------------------

    def refresh_date_updated(self) -> None:
        """Update the date_updated field with the current time (adds it if missing)."""
        self.system["date_updated"] = datetime.datetime.now().isoformat()
        self.logger.debug(
            f"Updated system.date_updated to {self.system['date_updated']}."
        )

    @property
    def sha256(self) -> str | None:
        hash = self.system.get("spec_sha256", None)
        if hash is None:
            self.logger.debug("Spec has no_spec_sha256 hash for verifying integrity.")
            return None
        if len(hash) != 64 or not re.match("[a-z0-9]{64}", hash):
            self.logger.warning(f"System spec_sha256 hash '{hash}' is malformed.")
        return hash

    def add_sha256(self) -> str:
        """Stamp ``spec_sha256`` with the digest of the active hash mode.

        Canonical (default) or legacy pre-0.10 digest under
        ``--spec-legacy-sha256``; validation accepts both either way.
        """
        self.system["spec_sha256"] = (
            self._legacy_digest()
            if self.config.spec_legacy_hash
            else canonical_spec_sha256(self._spec, self.inline_mamba_spec)
        )
        return self.system["spec_sha256"]

    def _legacy_file_hash(self) -> str | None:
        """Legacy migration candidate from the stored source file, or None."""
        if self._source_file is None or not self._source_file.is_file():
            return None
        try:
            return legacy_spec_sha256(self._source_file.read_text())
        except OSError:
            return None

    def validate_sha256(self, defer_repair: bool = False) -> bool:
        """Validate the sha256 hash of the spec which proves integrity unless we've been hacked.

        The stored hash is accepted when it matches the canonical digest
        (``canonical_spec_sha256``) or the legacy (pre-canonical) digest
        derived from the stored file's own text with the hash line blanked;
        accepting both is permanent by design.  A mismatch fails with a
        pointer to the re-stamp commands.  The check is non-mutating: the
        stored hash is left in place; re-stamping happens via ``--spec-update``
        or ``hubenv relock``, under the active hash mode
        (``--spec-legacy-sha256`` selects the legacy digest).

        With ``defer_repair`` (``--spec-update-hash``), a missing or stale
        hash is reported as a warning instead of an error, so the run
        continues to the later ``--spec-update-hash`` step that re-stamps it.
        """
        expected_hash = self.system.get("spec_sha256")
        if not expected_hash:
            if defer_repair:
                return self.logger.warning(
                    "Spec has no spec_sha256 hash; --spec-update-hash will stamp one."
                )
            return self.logger.error("Spec has no spec_sha256 hash to validate.")
        if self._stored_hash_is_valid():
            self.logger.debug(f"Spec-sha256 {expected_hash} validated.")
            return True
        if defer_repair:
            return self.logger.warning(
                f"Spec-sha256 {expected_hash} is stale or incorrect; "
                "--spec-update-hash will re-stamp it during this run."
            )
        canonical = canonical_spec_sha256(self._spec, self.inline_mamba_spec)
        return self.logger.error(
            f"Spec-sha256 {expected_hash} did not match canonical hash {canonical}; "
            "re-stamp with nbw --spec-update or hubenv relock (add "
            "--spec-legacy-sha256 to stamp the pre-canonical digest for "
            "older, pre-canonical consumers)."
        )

    # ---------------------------- validation ----------------------------------

    ALLOWED_KEYWORDS: dict[str, Any] = {
        "dev_overrides": _OVERRIDES_SCHEMA,
        "deactivated_dev_overrides": _OVERRIDES_SCHEMA,
        "image_spec_header": [
            "image_name",
            "description",
            "valid_on",
            "expires_on",
            "python_version",
            "deployment_name",
            "kernel_name",
            "environment_name",
            "display_name",
            "shelf_name",
            "manager",
        ],
        "repositories": ["url", "ref", "ignore"],
        # Assets is the spec-driven copy list. Each flattened entry declares
        # exactly one kind: repo (git source; 2.0), uri (http(s) download that
        # must carry a sha256 pin; 2.7), or inline (literal file content,
        # pinned by construction; 2.7). owner/group/mode are optional install
        # metadata applied at the fixed asset install point (2.7); when unset,
        # ownership stays whatever the copying user produces (historically
        # jovyan:users) and mode stays umask-default. Grouped parents carry
        # only repo/ref/items; inheritance happens in flatten_asset_entries.
        "assets": [
            {
                "repo": None,
                "ref": None,
                "source": None,
                "destination": None,
                "contents_only": None,
                "items": None,
                "owner": None,
                "group": None,
                "mode": None,
                "sha256": None,
                "uri": None,
                "inline": None,
            }
        ],
        "refdata_dependencies": ["install_files", "other_variables", "remote_data"],
        "environment_vars": None,
        "test_environment_vars": None,
        "environment_spec": ["uri", "repo", "path"],
        "extra_mamba_packages": [],
        "common_mamba_packages": [],
        "extra_pip_packages": [],
        "common_pip_packages": [],
        "apt_packages": [],
        "dockerfile_aux_sh": None,
        "override_pip_versions": [],
        "selected_notebooks": [
            "repo",
            "root_directory",
            "include_subdirs",
            "exclude_subdirs",
            "tests",
        ],
        # Chainable specs (2.6): root_image marks a root/base spec whose root
        # input is a digest-pinned OS image; base marks a base-derived spec
        # chained onto a built base image. Mutually exclusive; validated in
        # spec_validator._validate_chain_sections.
        "root_image": {
            "name": None,
            "digest": None,
            "micromamba": {"name": None, "digest": None},
        },
        "base": {
            "spec": {
                "repo": None,
                "ref": None,
                "path": None,
                "spec_sha256": None,
            },
            "image": {"name": None, "digest": None},
        },
        "out": [
            "repositories",
            "test_notebooks",
            "spi_packages",
            "mamba_spec",
            "mamba_locks",
            "pip_requirement_files",
            "pip_map",
            "package_versions",
            "data",
        ],
        "commands": ["mamba", "pip", "favor"],
        "system": {
            "commands": {
                "mamba": None,
                "pip": None,
                "favor": None,
            },
            "spec_version": None,
            "spec_sha256": None,
            "archive_format": None,
            "spi": {
                "repo": None,
                "ref": None,
            },
            "nb-wrangler": {
                "repo": None,
                "ref": None,
            },
            "primary_repo": None,
            "date_updated": None,
        },
    }

    REQUIRED_KEYWORDS: dict[str, Any] = {
        # Assets is optional - not included in required keywords unless specified otherwise.
        "image_spec_header": [
            "image_name",
            "kernel_name",
            "deployment_name",
            "python_version",
            "valid_on",
            "expires_on",
        ],
        "repositories": [],
        "system": {
            "spec_version": None,
            "spi": ["repo"],
            "nb-wrangler": ["repo"],
            "date_updated": None,
        },
    }

    def validate(self) -> bool:
        """Perform comprehensive validation on the loaded specification."""
        self._is_validated = False
        if self.validator.validate():
            self._is_validated = True
            self.logger.debug("Spec validated.")
            return True
        else:
            return self.logger.error("Spec validation failed.")

    def _ensure_validated(self) -> None:
        """Ensure the spec has been validated before accessing data."""
        if not self._is_validated:
            raise RuntimeError("Spec must be validated before accessing data")

    # -------------------------------- notebook and repository collection --------------------------------------

    def get_repository_urls(self) -> list[str]:
        """Get all unique repository URLs from the spec."""
        self._ensure_validated()
        return [repo["url"] for repo in self.repositories.values()]

    def get_repository_refs(self) -> dict[str, str | None]:
        """Get repository URLs mapped to their refs from the spec."""
        self._ensure_validated()
        return {
            repo["url"]: utils.resolve_vars(repo.get("ref", "main"), dict(os.environ))
            for repo in self.repositories.values()
        }

    def get_output_repository_refs(self) -> dict[str, str | None]:
        """Get repository URLs mapped to their refs from the spec output section."""
        self._ensure_validated()
        output_repos = self.get_output_data("repositories", {})
        return {
            repo_info.get("url"): repo_info.get("ref")
            for repo_info in output_repos.values()
            if repo_info
        }

    def _get_repo_dir(self, name: str, selection: dict[str, Any]) -> Path:
        """Get the path to the repository directory."""
        repo_name = selection["repo"]
        if repo_name not in self.repositories:
            raise RuntimeError(
                f"Unknown repository '{repo_name}' in selection block '{name}'"
            )
        repo_url = self.repositories[repo_name]["url"]
        basename = os.path.basename(repo_url).replace(".git", "")
        return self.config.repos_dir / basename

    def collect_notebook_paths(self) -> list[dict[str, list[str]]]:
        self._ensure_validated()
        return self._collected_paths(
            "**/*.ipynb",
            "notebooks",
            r"(^|/)\.ipynb_checkpoints(/|/.*-checkpoint\.ipynb$)",
        )

    def get_requirements_files(self) -> list[dict[str, list[str]]]:
        self._ensure_validated()
        return self._collected_paths("**/requirements.txt", "code")

    def flatten_req_data(self, req_data: list[dict[str, list[str]]]) -> list[str]:
        """Flatten `req_data` from it's selector to contributed files mapping
        into a simple list of package files.
        """
        combined_files = []
        for contribution in req_data:
            _, file_list = list(contribution.items())[0]
            combined_files.extend(file_list)
        return sorted(list(set(combined_files)))

    def flatten_req_files(
        self, req_data: list[dict[str, list[str]]]
    ) -> dict[str, list[str]]:
        """Flatten `req_data` from it's selector to contributed files mapping
        into a simple list of package files.
        """
        combined_file_map = {}
        for contribution in req_data:
            file, data_list = next(iter(contribution.items()))
            combined_file_map[file] = data_list
        return combined_file_map

    def _collected_paths(
        self, file_glob: str, kind: str, extra_excludes=None
    ) -> list[dict[str, list[str]]]:
        """Process a notebook selection entry, applying include/exclude subdirectory filters.

        Args:
            file_glob: A glob pattern to pick candidate files under repo_dir/root_directory.
            kind: The contribution class being collected ("notebooks" or "code");
                selection blocks whose repo lists *kind* under its ``ignore``
                contribute nothing.
            entry: A notebook selection dict with keys like 'repo', 'root_directory',
                'include_subdirs', and 'exclude_subdirs'.
            repo_dir: The path to the cloned repository directory.
            root_directory: Optional subdirectory within the repo to search from.

        Returns:
            Set of notebook paths (strings) matching the include/exclude criteria,
            possibly including bare parent-directory paths for package-only dirs.

            [ selector : [ { file }]]
        """
        results = []
        for name, entry in self.notebook_selections.items():
            repo_name = entry["repo"]
            if self.contribution_ignored(repo_name, kind):
                self.logger.debug(
                    f"Skipping selection '{name}': repo '{repo_name}' ignores "
                    f"contribution class '{kind}'."
                )
                continue
            base_path = self._get_repo_dir(name, entry)
            root_directory = entry.get("root_directory", ".")
            if root_directory:
                base_path = base_path / root_directory
            include_subdirs = list(entry.get("include_subdirs", [r"."]))
            exclude_subdirs = list(entry.get("exclude_subdirs", []))
            if extra_excludes:
                exclude_subdirs.append(extra_excludes)
            paths = self._collect_paths(
                file_glob, base_path, include_subdirs, exclude_subdirs
            )
            results.append({name: sorted([str(path) for path in paths])})
        return results

    def _collect_paths(
        self,
        file_glob: str,
        base_path: Path,
        include_subdirs: list[str],
        exclude_subdirs: list[str],  # noqa: E501 - signature readability
    ) -> set[str]:
        """Find filepaths under `base_path` that match `file_glob` and
        a regex from `include_dirs` but do not match any regexes in
        exclude_subdirs.

        Args:
            base_path: Root directory to scan for files.
            file_glob: Glob expression to search under base_path for matching files.
            include_subdirs: Regex patterns (as in selection blocks) that a dir path
                must match.
            exclude_subdirs: Regex patterns that cause a directory to be skipped.

        Returns:
            Set of filepaths,  nominally for notebook.ipynb or requirements.txt files.
        """
        possible_files = set(str(p) for p in list(base_path.glob(file_glob)))
        included = self._match_paths("Including", possible_files, include_subdirs)
        excluded = self._match_paths("Excluding", included, exclude_subdirs)
        included = included - excluded
        return included

    def _match_paths(
        self,
        verb: str,
        possible_paths: set[str],
        regexes: list[str],
    ) -> set[str]:
        """Filter path strings by matching against a list of regex patterns.

        Args:
            verb: Log action verb (e.g., 'Including', 'Excluding') for log messages.
            possible_paths: List of path strings to filter; these may be notebook
                files or bare directory paths depending on the caller.
            regexes: List of regex patterns. A path is matched if any pattern
                matches it.

        Returns:
            Set of path strings that matched at least one regex pattern.
        """
        matched = set()
        for path_str in possible_paths:
            path = Path(path_str)
            for regex in regexes:
                if re.search(regex, path_str):
                    notebook_glob = list(path.parent.glob(r"*.ipynb"))
                    if path.name.endswith(".txt") and not notebook_glob:
                        orphan = "(orphan) "
                    else:
                        orphan = ""
                    self.logger.debug(
                        f"{verb} {orphan}path {path_str} based on regex: '{regex}'."
                    )
                    matched.add(path_str)
                    break

        return matched
