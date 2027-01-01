"""Main NotebookWrangler class orchestrating the curation process."""

import os
import sys
import tempfile
from pathlib import Path
from collections.abc import Callable
import copy

from .constants import NBW_URI, LOG_FILE
from .config import WranglerConfigurable
from .logger import WranglerLoggable
from .spec_manager import SpecManager, is_base_env_name
from .repository import RepositoryManager
from .nb_processor import NotebookImportProcessor
from .environment import WranglerEnvable
from .compiler import RequirementsCompiler
from .notebook_tester import NotebookTester
from .injector import get_injector
from .registry import RegistryManager
from .pantry import NbwPantrySet
from .data_wrangler import DataWrangler
from .wrangler_mixin import WranglerWorkflowMixin
from . import utils


def lock_for_platform(locks: list, subdir: str) -> dict | None:
    """Return the lock entry recorded for *subdir*, or None.

    ``out.mamba_locks`` is a list of entries, each carrying an explicit
    ``platform`` plus its per-package lock list.
    """
    if not subdir:
        return None
    for entry in locks or []:
        if isinstance(entry, dict) and entry.get("platform") == subdir:
            return entry
    return None


def lock_entry_replaced(locks: list, entry: dict) -> list:
    """Return a copy of *locks* where *entry* replaces its platform's element.

    Re-locking a platform overwrites that platform's entry in place (keeping
    the other entries' positions, so spec diffs stay legible); a platform
    locked for the first time appends a new element.
    """
    result = copy.deepcopy(locks or [])
    for i, existing in enumerate(result):
        if isinstance(existing, dict) and existing.get("platform") == entry["platform"]:
            result[i] = entry
            return result
    result.append(entry)
    return result


def lock_entry_retired(locks: list, subdir: str) -> list:
    """Return a copy of *locks* with *subdir*'s entry removed."""
    return [
        entry
        for entry in copy.deepcopy(locks or [])
        if not isinstance(entry, dict) or entry.get("platform") != subdir
    ]


def locked_platforms(locks: list) -> list:
    """Sorted list of platforms a locks list covers (for logging)."""
    return sorted(
        str(entry.get("platform", "unknown"))
        for entry in locks or []
        if isinstance(entry, dict)
    )


def valid_lock_packages(packages: object, platform: str | None) -> bool:
    """Return whether a package list is nonempty, unique, and URL-valid."""
    if not isinstance(packages, list) or not packages:
        return False
    if not all(
        utils.valid_explicit_lock_package(package, platform) for package in packages
    ):
        return False
    return len(packages) == len(set(packages))


def valid_lock_entry(entry: object) -> bool:
    """Return whether one recorded lock has the complete explicit-lock shape."""
    if not isinstance(entry, dict) or set(entry) != {"platform", "locked", "packages"}:
        return False
    platform = entry.get("platform")
    if not isinstance(platform, str) or not platform:
        return False
    if not isinstance(entry.get("locked"), str) or not entry["locked"]:
        return False
    return valid_lock_packages(entry.get("packages"), platform)


def valid_lock_list(locks: object) -> bool:
    """Return whether locks are non-empty, well-formed, and platform-unique."""
    return (
        isinstance(locks, list)
        and bool(locks)
        and all(valid_lock_entry(entry) for entry in locks)
        and len({entry["platform"] for entry in locks}) == len(locks)
    )


def _parse_ls_remote_tags(result: object) -> list[str]:
    """Parse tag names from ``git ls-remote --tags`` output.

    Each output line looks like ``abc123...\\trefs/tags/2026.2.0``.
    The short tag name is extracted, stripping the ``refs/tags/`` prefix
    and the ``^{}`` suffix used for annotated tag dereferences.
    """
    stdout = ""
    if hasattr(result, "stdout") and result.stdout:
        stdout = result.stdout  # type: ignore[attr-defined]
    elif isinstance(result, str):
        stdout = result
    tags: list[str] = []
    for line in stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        ref_name = parts[1]
        if not ref_name.startswith("refs/tags/"):
            continue
        tag = ref_name[len("refs/tags/") :]
        if tag.endswith("^{}"):
            tag = tag[:-3]
        tags.append(tag)
    return tags


class NotebookWrangler(
    WranglerConfigurable, WranglerLoggable, WranglerEnvable, WranglerWorkflowMixin
):
    """Main wrangler class for processing notebooks."""

    def __init__(self):
        super().__init__()
        self.logger.info("Loading and validating spec", self.config.spec_file)
        self.spec_manager = SpecManager.load_and_validate(self.config.spec_file)
        if self.spec_manager is None:
            raise RuntimeError("SpecManager is not initialized.  Cannot continue.")
        self.pantry = NbwPantrySet.from_env()
        self.pantry_shelf = self.pantry.get_shelf(self.spec_manager.shelf_name)
        if self.config.repos_dir == NBW_URI:
            self.config.repos_dir = self.pantry_shelf.notebook_repos_path
        else:
            self.config.repos_dir = Path(self.config.repos_dir)
        self.repo_manager = RepositoryManager(self.config.repos_dir)
        self.registry_manager = RegistryManager()
        self.notebook_import_processor = NotebookImportProcessor()
        self.tester = NotebookTester(self.spec_manager)
        self.compiler = RequirementsCompiler(
            spec_manager=self.spec_manager, repo_manager=self.repo_manager
        )
        self._root_target_tempdir: tempfile.TemporaryDirectory | None = None
        self._root_target_active = False
        self._configure_root_environment()
        self.injector = get_injector(self.repo_manager, self.spec_manager)
        self.data_wrangler = DataWrangler(
            self.spec_manager, self.pantry, self.repo_manager, self.env_manager
        )
        # Resolve mamba/pip commands after spec is loaded so spec system.commands can override.
        self.config.resolve_commands_from_spec(self.spec_manager)
        # Store compiled artifacts
        self.compiled_kernel_name: str | None = None
        # Create output directories
        self.config.output_dir.mkdir(parents=True, exist_ok=True)
        self.config.repos_dir.mkdir(parents=True, exist_ok=True)

    def _root_target_root(self) -> tuple[Path, bool]:
        """Choose a dedicated root prefix, never an existing caller root."""
        configured = os.environ.get("NBW_MM")
        if configured:
            candidate = Path(configured).absolute()
            state_dirs = ("conda-meta", "envs", "pkgs")
            if not any((candidate / name).exists() for name in state_dirs):
                return candidate, False
        temporary = tempfile.TemporaryDirectory(prefix="nbw-root-")
        self._root_target_tempdir = temporary
        return Path(temporary.name), True

    def _configure_root_environment(self) -> None:
        """Route root-image operations through an internal target prefix."""
        if not self.spec_manager.root_image:
            return
        root, temporary = self._root_target_root()
        prefix = root / "envs" / "base"
        for manager in (self.env_manager, self.compiler.env_manager):
            manager.set_target_prefix(prefix, root=root, temporary=temporary)
        self._root_target_active = True
        self.logger.debug(f"Root environment target prefix: {prefix}")

    @property
    def deployment_name(self):
        """Nominally the branch of science-platform-images this build will target."""
        return self.spec_manager.deployment_name if self.spec_manager else None

    @property
    def environment_name(self):
        """Conda/micromamba environment name (may differ from kernel_name for 'python3').

        Delegates to SpecManager.environment_name for canonical mapping.
        """
        if self.spec_manager:
            return self.spec_manager.environment_name
        else:
            return None

    @property
    def env_name(self):
        """Deprecated alias for environment_name.

        Kept for backward compatibility; will be removed in a future version.
        """
        warn_msg = (
            "NotebookWrangler.env_name is deprecated and will be removed in a "
            "future version. Use environment_name or resolved_environment_name "
            "instead."
        )
        import warnings

        warnings.warn(warn_msg, DeprecationWarning, stacklevel=2)
        return self.environment_name

    @property
    def kernel_display_name(self) -> str | None:
        """More readable version of kernel name visible in JupyterLab menu."""
        return (
            self.spec_manager.display_name
            if self.spec_manager
            else self.environment_name
        )

    @property
    def pip_packages(self) -> list[str]:
        """Pip packages to install: exactly the pinned lines recorded in the
        spec's ``out.pip_compiler_output`` section.  This is the version
        stability contract that keeps ``--reinstall`` faithful to the spec."""
        output = self.spec_manager.get_output_data("pip_compiler_output")
        return output.splitlines() if output else []

    @property
    def mamba_spec_file(self):
        return self.config.output_dir / f"{self.spec_manager.moniker}-mamba.yml"

    @property
    def pip_output_file(self):
        return self.config.output_dir / f"{self.spec_manager.moniker}-pip.txt"

    @property
    def extra_pip_output_file(self):
        return self.config.output_dir / f"{self.spec_manager.moniker}-extra-pip.txt"

    @property
    def override_pip_output_file(self):
        return self.config.output_dir / f"{self.spec_manager.moniker}-override-pip.txt"

    @property
    def override_pip_versions_file(self) -> str:
        """Write override pip versions to a file and return its path."""
        override_pip_versions = self.spec_manager.override_pip_versions
        if not override_pip_versions:
            return ""
        return utils.writelines(override_pip_versions, self.override_pip_output_file)

    @property
    def shelf_name(self) -> str:
        return self.spec_manager.shelf_name

    @property
    def archive_format(self):
        """Combines default + optional spec value + optional cli override into final format."""
        if self.config.env_archive_format:
            self.logger.warning(
                "Overriding spec'ed and/or default archive file format to",
                self.config.env_archive_format,
                "nominally to experiment, may not automatically unpack correctly.",
            )
            return self.config.env_archive_format
        else:
            return self.spec_manager.archive_format

    def main(self) -> bool:
        """Main processing method."""
        self.logger.debug(f"Starting wrangler configuration: {self.config}")
        try:
            return self._main_uncaught_core()
        except Exception as e:
            return self.logger.exception(e, f"Error during curation: {e}")

    def _main_uncaught_core(self) -> bool:
        """Execute the complete curation workflow based on configured workflow type."""
        self._apply_dev_mode_defaults()  # New call here

        if self.spec_manager._production_preflight_required() and not (
            self.spec_manager._validate_chain_provenance(
                self.repo_manager, self.registry_manager
            )
        ):
            return False

        if (
            self._production_lock_required()
            and self._validated_production_lock() is None
        ):
            return False

        if not self._setup_environment():
            return self.logger.error(
                "Failed to set up internal Python environment from spec."
            )

        if self.config.workflows:
            self.logger.info(f"Running workflows {self.config.workflows}.")

        # Define workflow mappings
        workflow_map = {
            "curation": self._run_development_workflow,
            "inject_spi": self._inject_spi_workflow,
            "reinstall": self._run_reinstall_spec_workflow,
            "data_curation": self._run_data_curation_workflow,
            "data_reinstall": self._run_data_reinstall_workflow,
            "reset_curation": self._run_reset_curation,
            "data_reset_curation": self._run_data_reset_curation,
        }
        for workflow in self.config.workflows:
            if workflow not in workflow_map:
                return self.logger.error(f"Undefined workflow {workflow}.")
            elif not workflow_map[workflow]():
                return self.logger.error(f"Workflow {workflow} failed.  Exiting...")

        # Return True only if all workflows AND explicit steps succeeded
        return self._run_explicit_steps()

    def _apply_dev_mode_defaults(self):
        """
        Applies implicit --dev settings based on the active workflow.
        Explicit --dev/--prod flags will always override these defaults.
        """
        if mode := os.environ.get("NBW_OVERRIDES_MODE"):
            self.logger.info(f"NBW_OVERRIDES_MODE is set to {mode}.")
            match mode:
                case "--prod":
                    self.config.prod = True
                    self.config.dev = False
                case "--dev":
                    self.config.prod = False
                    self.config.dev = True
                case None:
                    pass
                case _:
                    raise ValueError(
                        f"NBW_OVERRIDES_MODE should be --dev or --prod bit is '{mode}'."
                    )

        if self.config.prod:
            self.config.dev = False
            self.logger.info(
                "Production mode forced by --prod switch. Development overrides unused."
            )
            return

        # Determine if dev_overrides exist in the spec
        dev_overrides_exist = self.spec_manager.dev_overrides_exist()
        self.logger.debug("dev_overrides exist,  checking for --dev mode.")
        # Get the explicit --dev setting from CLI
        explicit_dev_cli = (
            self.config.dev
        )  # 'dev' is True if --dev was provided, False otherwise

        if (
            "curation" in self.config.workflows
            or "data_curation" in self.config.workflows
        ):
            if not explicit_dev_cli:  # If --dev was not explicitly set to True
                if dev_overrides_exist:
                    self.config.dev = True
                    self.logger.debug(
                        "Implicitly activating --dev for curation workflow as dev_overrides exist."
                    )
                else:
                    self.config.dev = False  # Default behavior if no overrides exist
                    self.logger.debug(
                        "No dev_overrides found. Curation will proceed without development overrides."
                    )

        elif (
            "reinstall" in self.config.workflows
            or "data_reinstall" in self.config.workflows
        ):
            if not explicit_dev_cli:  # If --dev was not explicitly set to True
                self.config.dev = (
                    False  # Implicitly deactivate --dev for reinstall workflows
                )
                self.logger.info(
                    "--reinstall or --data-reinstall w/o --dev implies --prod."
                )
            else:  # --dev was explicitly set by CLI
                if not dev_overrides_exist:
                    self.logger.warning(
                        "Explicit --dev used for reinstall workflow but no dev_overrides found in spec. Defaulting to --prod."
                    )
        else:
            self.logger.info(
                "For other workflows or isolated steps, default --dev to False unless explicitly specified."
            )
            if not explicit_dev_cli:
                self.config.dev = False
                self.config.prod = True
            else:
                self.config.dev = True
                self.config.prod = False
        self.logger.info(
            f"Final value --dev is set to {self.config.dev}. --prod is set to {self.config.prod}."
        )

    def _run_development_workflow(self) -> bool:
        """Execute steps for spec/notebook development workflow."""
        return self.run_workflow(
            "--curate",
            [
                self._prepare_all_repositories,
                self._spec_add,
                self._compile_mamba_requirements,
                self._initialize_environment,
                self._manage_mamba_lock,
                self._compile_pip_requirements,
                self._install_packages,
                self._save_final_spec,
            ],
        )

    def _run_data_curation_workflow(self) -> bool:
        """Execute steps for data curation workflow, defining spec for data."""
        return self.run_workflow(
            "--data-curate",
            [
                self._prepare_all_repositories,
                self._spec_add,
                self.data_wrangler.collect,
                self.data_wrangler.download,
                self.data_wrangler.update,
                self.data_wrangler.validate,
                self.data_wrangler.unpack,
                self._save_final_spec,
            ],
        )

    def _inject_spi_workflow(self) -> bool:
        """Execute steps for the build submission workflow."""
        if not self.run_workflow(
            "--inject-spi",
            [
                self._validate_spec,
                self._prepare_all_repositories,
                self._spi_inject_reqs,
            ],
        ):
            return False
        requires_branch_name = (
            self.config.spi_prune_docker
            or self.config.spi_image_build
            or self.config.spi_commit_message
            or self.config.spi_push_branch
            or self.config.spi_pr
        )
        if requires_branch_name:
            if not self._spi_cm_and_optional_build():
                return False
            return self._spi_commit_push_pr()
        else:  # No followon steps, limited worflow successful.
            return True

    def _spi_cm_and_optional_build(self) -> bool:
        if not self.config.spi_branch:
            self.config.spi_branch = self.injector.spi_injection_branch_name
        if not self.injector.branch(self.config.spi_branch):
            return False
        if not self.injector.add_injected_files():
            return False
        if self.config.spi_prune_docker and not self.injector.prune():
            return False
        if self.config.spi_image_build and not self.injector.build():
            return False
        return True

    def _spi_commit_push_pr(self) -> bool:
        """Optionally commit, push, and PR the injected SPI changes."""
        commit_message = self.config.spi_commit_message
        if not commit_message:
            commit_message = f"nb-wrangler: Automated SPI injection for spec {self.spec_manager.spec_file.name}"
        if not self.injector.commit(commit_message):
            return False
        if self.config.spi_push_branch:
            if not self.injector.push(self.config.spi_branch):
                return False
        else:
            return self.logger.info(
                "Skipping SPI push and PR as per configuration.  Branch changes are local only."
            )
        if self.config.spi_pr and not self.injector.create_pr(
            self.config.spi_branch, commit_message
        ):
            return False
        return True

    def _run_reinstall_spec_workflow(self) -> bool:
        """Execute steps for environment recreation from spec workflow."""
        required_outputs = ["mamba_spec", "pip_compiler_output"]
        if self._production_lock_required():
            required_outputs.append("mamba_locks")
        assert self.spec_manager is not None  # guaranteed by __init__
        if not self.spec_manager.outputs_exist(*required_outputs):
            return self.logger.error(
                "This workflow requires a precompiled spec with outputs",
                required_outputs,
            )
        return self.run_workflow(
            "--reinstall",
            [
                self._validate_spec,
                self._spec_add,
                self._initialize_environment,
                self._install_packages,
            ],
        )

    def _run_data_reinstall_workflow(self) -> bool:
        """Execute steps for data curation workflow, defining spec for data."""
        return self.run_workflow(
            "--data-reinstall",
            [
                self._validate_spec,
                self._spec_add,
                self.data_wrangler.download,
                self.data_wrangler.validate,
                self.data_wrangler.unpack,
            ],
        )

    def _run_reset_curation(self) -> bool:
        return self.run_workflow(
            "--reset-curation",
            [
                self._delete_repos,
                self._delete_environment,
                self._env_compact,
                self._reset_spec,
                self._save_final_spec,
                self._reset_log,
            ],
            continue_on_failure=True,
        )

    def _run_data_reset_curation(self) -> bool:
        return self.run_workflow(
            "--data-reset-curation",
            [
                self._delete_repos,
                self.data_wrangler.delete,
                self.data_wrangler.reset_spec,
                self._save_final_spec,
                self._reset_log,
            ],
            continue_on_failure=True,
        )

    def _run_explicit_steps(self) -> bool:
        """Execute steps for spec/notebook development workflow."""
        flags_and_steps: list[tuple[bool, Callable]] = [
            (self.config.spec_disable_dev_overrides, self._spec_disable_dev_overrides),
            (self.config.clone_repos, self._prepare_all_repositories),
            (self.config.packages_compile, self._compile_requirements),
            (self.config.env_init, self._initialize_environment),
            (self.config.env_lock, self._manage_mamba_lock),
            (self.config.packages_install, self._install_packages),
            (self.config.test_all or self.config.test_imports, self._test_imports),
            (self.config.test_all or self.config.test_notebooks, self._test_notebooks),
            (self.config.spec_update_hash, self._update_spec_sha256),
            (self.config.spec_validate, self._validate_spec),
            (self.config.spec_name, self._spec_name),
            (self.config.print_wrangler_repo, self._print_wrangler_repo),
            (self.config.print_wrangler_ref, self._print_wrangler_ref),
            (self.config.print_repo_tags, self._print_repo_tags),
            (self.config.env_pack, self._pack_environment),
            (self.config.env_unpack, self._unpack_environment),
            (self.config.env_register, self._register_environment),
            (self.config.env_unregister, self._unregister_environment),
            (self.config.env_print_name, self._env_print_name),
            (self.config.env_activate, self._env_activate),
            (self.config.spec_add, self._spec_add),
            (self.config.spec_list, self._spec_list),
            (self.config.data_collect, self.data_wrangler.collect),
            (self.config.data_list, self.data_wrangler.list_data),
            (self.config.data_download, self.data_wrangler.download),
            (self.config.data_delete, self.data_wrangler.delete),
            (self.config.data_update, self.data_wrangler.update),
            (self.config.data_validate, self.data_wrangler.validate),
            (self.config.data_unpack, self.data_wrangler.unpack),
            (self.config.data_pack, self.data_wrangler.pack),
            (self.config.data_print_exports, self.data_wrangler.print_exports),
            (self.config.data_symlinks, self.data_wrangler.symlink_install_data),
            (
                self.config.data_clean_symlinks,
                self.data_wrangler.clean_symlink_install_data,
            ),
            (self.config.repos_clean is not None, self._clean_repos),
            (self.config.delete_repos, self._delete_repos),
            (self.config.packages_uninstall, self._uninstall_packages),
            (self.config.env_delete, self._delete_environment),
            (self.config.env_archive_delete, self._env_archive_delete),
            (self.config.env_kernel_cleanup, self._cleanup_kernels),
            (self.config.env_compact, self._env_compact),
            (self.config.spec_reset, self._reset_spec),
            (self.config.data_reset_spec, self.data_wrangler.reset_spec),
            (self.config.reset_log, self._reset_log),
            (self.config.spi_image_name, self._spi_image_name),
            (self.config.spi_inject_reqs, self._spi_inject_reqs),
            (self.config.spi_prune_docker, self.injector.prune),
            (self.config.spi_image_build, self.injector.build),
            (self.config.spi_run_lab, self.injector.run_lab),
            (self.config.spi_image_test is not None, self._spi_image_test),
            (self.config.spi_image_scan, self._spi_image_scan),
            (self.config.docker_pull is not None, self._docker_pull),
            (self.config.docker_cat is not None, self._docker_cat),
            (self.config.docker_list is not None, self._docker_list),
        ]
        if any(item[0] for item in flags_and_steps):
            self.logger.info("Running any explicitly selected steps.")
        for flag, step in flags_and_steps:
            if flag:
                self.logger.info("Explicit Step", step.__name__)
                if not step():
                    self.logger.error("FAILED Step", step.__name__, "... stopping...")
                    return False
        return True

    def _docker_pull(self) -> bool:
        """Pull a Docker image."""
        if self.config.docker_pull:
            return self.registry_manager.pull(self.config.docker_pull)
        return True

    def _docker_cat(self) -> bool:
        """Cat /spec.yaml from a Docker image."""
        if self.config.docker_cat:
            content = self.registry_manager.cat_spec(self.config.docker_cat)
            if content:
                print(content)
                return True
            return False
        return True

    def _docker_list(self) -> bool:
        """List specs from the registry."""
        if self.config.docker_list:
            tags = self.registry_manager.list_specs(self.config.docker_list)
            for tag in tags:
                print(tag)
        return True

    def _cleanup_kernels(self) -> bool:
        """Clean up dead kernels from the user's Jupyter registry."""
        return self.env_manager.cleanup_dead_kernels()

    def _reset_log(self):
        """Reset the log file."""
        self.logger.info(
            f"Resetting / deleting log file.  No {LOG_FILE} will be created for this wrangler run."
        )
        return self.logger._close_and_remove_logfile()

    def _spec_disable_dev_overrides(self) -> bool:
        self.logger.info(
            "Marking dev_overrides section of spec disabled. Edit/remove mark to re-enable."
        )
        return self.spec_manager.spec_disable_dev_overrides()

    def _is_commit_hash(self, ref: str) -> bool:
        """Return True if *ref* looks like a 40‑character hexadecimal commit hash."""
        return len(ref) == 40 and all(c in "0123456789abcdefABCDEF" for c in ref)

    def _prepare_all_repositories(self, floating_mode=True) -> bool:
        """
        Prepares all repositories (SPI and notebook repos) by cloning,
        updating, and cleaning them according to the spec and CLI flags.
        """
        self.logger.info("Preparing all repositories.")

        # Collect repositories to prepare
        all_repos_to_prepare = self._collect_repositories_to_prepare(floating_mode)

        # Prepare each repository and get resolved states
        try:
            resolved_repo_states, resolved_ref_names = (
                self.repo_manager.prepare_repositories(
                    all_repos_to_prepare, floating_mode
                )
            )
        except RuntimeError as e:
            return self.logger.error(f"Failed to prepare repositories: {e}")

        # Collect notebook paths and imports
        notebook_paths = self.spec_manager.collect_notebook_paths()
        nb_to_imports = self.notebook_import_processor.extract_imports(notebook_paths)

        # Update spec with resolved repository states
        output_repos_for_spec = copy.deepcopy(self.spec_manager.repositories)
        input_refs = {url: ref for url, ref in all_repos_to_prepare.items()}
        self._update_spec_with_repo_states(
            output_repos_for_spec, resolved_repo_states, input_refs, resolved_ref_names
        )

        # Update SPI ref with resolved hash
        spi_output = copy.deepcopy(self.spec_manager.spi)
        spi_url = spi_output.get("repo")
        if spi_url and spi_url in resolved_repo_states:
            spi_output["ref"] = resolved_repo_states[spi_url]

        # Save updated spec
        return self.spec_manager.revise_and_save(
            self.config.output_dir,
            add_sha256=not self.config.spec_ignore_hash,
            repositories=copy.deepcopy(output_repos_for_spec),
            spi=spi_output,
            test_notebooks=notebook_paths,
            nb_to_imports=nb_to_imports,
        )

    def _collect_repositories_to_prepare(self, floating_mode=True):
        """Collect all repositories that need to be prepared."""
        all_repos_to_prepare = {}

        # Add SPI repo if applicable
        if not (
            self.config.packages_omit_spi
            and not self.config.inject_spi
            and not self.config.submit_for_build
        ):
            if floating_mode or self.config.dev:
                spi_info = self.spec_manager.spi
            else:  # locked mode
                spi_info = self.spec_manager.get_output_data(
                    "spi", self.spec_manager.spi
                )
            spi_url = spi_info.get("repo")
            spi_ref = spi_info.get("ref")
            if spi_url:
                all_repos_to_prepare[spi_url] = spi_ref or "main"

        # Add notebook repos
        notebook_repo_urls = self.spec_manager.get_repository_urls()
        if floating_mode:
            notebook_repo_refs = self.spec_manager.get_repository_refs()
        else:  # Locked mode
            notebook_repo_refs = self.spec_manager.get_output_repository_refs()
            if not notebook_repo_refs:
                self.logger.warning(
                    "Locked mode is on, but no refs found in spec output for notebook repos. Falling back to input spec refs."
                )
                notebook_repo_refs = self.spec_manager.get_repository_refs()

            if self.config.dev:
                # In dev mode, we want to allow dev_overrides to take precedence over locked refs
                for repo_name in self.spec_manager.dev_overrides_repositories:
                    # Use the fully-resolved repo info from spec_manager.repositories
                    # which already has the dev_overrides applied.
                    repo_info = self.spec_manager.repositories.get(repo_name)
                    if repo_info:
                        url = repo_info.get("url")
                        ref = repo_info.get("ref")
                        if url and ref:
                            notebook_repo_refs[url] = ref

        for url in notebook_repo_urls:
            all_repos_to_prepare[url] = notebook_repo_refs.get(url, "main")

        return all_repos_to_prepare

    def _update_spec_with_repo_states(
        self,
        output_repos_for_spec,
        resolved_repo_states,
        input_refs=None,
        resolved_ref_names=None,
    ):
        """Update the spec with resolved repository states."""
        for name, repo_data in output_repos_for_spec.items():
            if repo_data["url"] in resolved_repo_states:
                repo_data["ref"] = resolved_repo_states[repo_data["url"]]
            repo_data.pop("branch", None)
            repo_data.pop("hash", None)

            # Add resolved_ref for non-commit-hash refs (e.g., tag "2026.2" -> "2026.2.2")
            url = repo_data.get("url", "")
            if url in (input_refs or {}):
                desired_ref = input_refs[url]
                if not self._is_commit_hash(desired_ref) and resolved_ref_names:
                    resolved_tag = resolved_ref_names.get(url)
                    if resolved_tag:
                        repo_data["resolved_ref"] = resolved_tag

    def _prepare_all_repositories_locked(self) -> bool:
        return self._prepare_all_repositories(floating_mode=False)

    def _spec_add(self) -> bool:
        """Add a new spec to the pantry."""
        self.pantry_shelf.set_wrangler_spec(self.config.spec_file)
        return True

    def _spec_name(self) -> bool:
        """Based on the spec content, generate a name suitable for referring to this image/build and print to stdout."""
        print(self.spec_manager.spec_name)
        return True

    def _print_wrangler_repo(self) -> bool:
        """Print the nb-wrangler repository URL associated with this spec."""
        print(self.spec_manager.nb_wrangler.get("repo", ""))
        return True

    def _print_wrangler_ref(self) -> bool:
        """Print the nb-wrangler repository ref associated with this spec."""
        print(self.spec_manager.nb_wrangler.get("ref", ""))
        return True

    def _print_repo_tags(self) -> bool:
        """Print repository URLs with resolved references using ``git ls-remote``.

        For each repo defined in the spec (notebook repos + SPI repo):
        1. Fetch tags via ``git ls-remote --tags origin <url>`` (no clone needed).
        2. If the spec's ``ref`` is a version-prefix (e.g. ``2026.2``, looks like
           ``x.y``), return the tag ``x.y.z`` with the greatest ``z`` from the
           remote tags. Otherwise return the spec's ``ref`` as-is (e.g. ``main``).
        """
        repos = self._collect_repos_for_print()
        for url, ref in repos.items():
            resolved = self._resolve_ref_via_ls_remote(url, ref)
            print(f"{url} {resolved}")
        return True

    def _collect_repos_for_print(self) -> dict[str, str]:
        """Gather ``{url: ref}`` from spec repositories and SPI repo."""
        repos: dict[str, str] = {}
        # Notebook repos: spec_manager.repositories applies dev_overrides in --dev mode.
        for repo_data in self.spec_manager.repositories.values():
            url = repo_data.get("url")
            if url:
                ref = repo_data.get("ref", "main") or "main"
                repos[url] = ref
        return repos

    def _resolve_ref_via_ls_remote(self, url: str, ref: str) -> str:
        """Resolve *ref* for *url* using ``git ls-remote --tags``.

        Commit hashes are returned as-is. Version prefixes (e.g. ``2026.2``)
        are resolved to the highest ``x.y.z`` tag. Other refs fall back to
        the original value.
        """
        if self._is_commit_hash(ref):
            return ref
        ls_tags_cmd = ["git", "ls-remote", "--tags", url]
        result = self.env_manager.wrangler_run(ls_tags_cmd, check=False)
        self.logger.debug("ls-remote --tags output:", result.stdout)
        tags = _parse_ls_remote_tags(result)
        self.logger.debug("Parsed tags:", tags)
        selected = utils.select_highest_patch_tag(tags, ref)
        self.logger.debug("Highest tag:", selected)
        return selected if selected else ref

    def _spec_list(self) -> bool:
        """List the available shelves/specs in the pantry."""
        self.logger.info("Listing available shelves/specs in pantry.")
        return self.pantry.print_shelves()

    def _collect_repo_urls(self) -> list[str]:
        """Gather notebook repo URLs plus the SPI repo URL from the spec output."""
        output_repos = self.spec_manager.get_output_data("repositories", {})
        urls = [repo["url"] for repo in output_repos.values()]
        if spi_info := self.spec_manager.get_output_data("spi"):
            if spi_url := spi_info.get("repo"):
                urls.append(spi_url)
        return urls

    def _clean_repos(self) -> bool:
        """Clean up specified patterns in cloned repositories."""
        if self.config.repos_clean is None:
            return True
        urls = self._collect_repo_urls()
        patterns = self.config.repos_clean
        if isinstance(patterns, str):
            patterns = [patterns]
        return self.repo_manager.clean_repos(urls, patterns)

    def _delete_repos(self) -> bool:
        """Delete notebook and SPI repo clones."""
        urls = self._collect_repo_urls()
        return self.repo_manager.delete_repos(urls)

    def _compile_requirements(self) -> bool:
        """
        Compiles the full environment, stores artifacts, and saves them to the spec.
        """
        if not self._compile_mamba_requirements():
            return self.logger.error("Failed to compile mamba requirements.")
        if not self._compile_pip_requirements():
            return self.logger.error("Failed to compile pip requirements.")
        return True

    def _compile_mamba_requirements(self) -> bool:
        self.logger.info("Compiling full environment definition.")
        (
            self.compiled_kernel_name,
            final_mamba_spec_dict,
            mamba_package_map,
        ) = self.compiler.consolidate_environment(self.injector, self.config.output_dir)
        self.logger.debug("Consolidated environment definition.")

        compiled_mamba_spec_str = utils.yaml_block(
            utils.yaml_dumps(final_mamba_spec_dict)
        )

        try:
            # Save artifacts to the spec's output section
            return self.spec_manager.revise_and_save(
                self.config.output_dir,
                add_sha256=not self.config.spec_ignore_hash,
                kernel_name=self.resolved_kname,
                mamba_spec=compiled_mamba_spec_str,
                mamba_package_map=mamba_package_map,
            )
        except Exception as e:
            return self.logger.error(f"Failed to save compiled mamba spec: {e}")

    def _compile_pip_requirements(self) -> bool:

        non_mamba_pip_package_files = self.compiler.consolidate_packages(
            self.injector, self.config.output_dir
        )

        self.logger.debug(
            "Compiling pip requirements from constraints:", non_mamba_pip_package_files
        )

        pip_file_paths = []
        for item in non_mamba_pip_package_files:
            if isinstance(item, str):
                # self.logger.debug(f"Appending from old style {item}.")
                pip_file_paths.append(item)  # original format,  filepath only
            elif isinstance(item, dict):
                # self.logger.debug(f"Appending from new style {item}.")
                pip_file_paths.append(list(item.keys())[0])  # with package lists
            else:
                raise RuntimeError(
                    "Unexpected out format for non_mamba_pip_package_files"
                )

        if not self.spec_manager.revise_and_save(
            self.config.output_dir,
            add_sha256=not self.config.spec_ignore_hash,
            non_mamba_pip_package_files=non_mamba_pip_package_files,
        ):
            return False
        if not self._save_final_spec():
            return False

        if not self.compiler.compile_requirements(
            pip_file_paths,
            self.pip_output_file,
            self.override_pip_versions_file,
        ):
            return self.logger.error("Failed to compile pip package versions.")

        for filename in ["extra_pip_packages.txt", "common_pip_packages.txt"]:
            try:
                (self.config.output_dir / filename).unlink()
            except FileNotFoundError:
                pass

        compiled_pip_packages_str = utils.yaml_block(self.pip_output_file.open().read())

        # Save artifacts to the spec's output section
        return self.spec_manager.revise_and_save(
            self.config.output_dir,
            add_sha256=not self.config.spec_ignore_hash,
            pip_compiler_output=compiled_pip_packages_str,
        )

    def _production_lock_required(self) -> bool:
        """Whether this run must replay a lock for the active platform."""
        if self.config.dev or "curation" in self.config.workflows:
            return False
        return (
            "reinstall" in self.config.workflows
            or self.config.submit_for_build
            or self.config.spi_image_build
            or (self.config.prod and self.config.env_init)
        )

    def _production_lock_for_platform(self, locks, subdir: str) -> dict | None:
        """Select a structurally valid lock for one required platform."""
        if not valid_lock_list(locks):
            self.logger.error(
                "Production reinstall/build requires well-formed, unique, non-empty mamba locks."
            )
            return None
        lock_entry = lock_for_platform(locks, subdir)
        if lock_entry is None:
            self.logger.error(
                f"No mamba lock recorded for required platform '{subdir}'; "
                f"recorded platforms: {locked_platforms(locks)}."
            )
        return lock_entry

    def _production_lock_coverage(self, locks: list, mamba_spec: str) -> bool:
        """Check every lock against the compiled conda dependency list."""
        try:
            return all(
                self.env_manager.lock_covers_spec(entry, mamba_spec) for entry in locks
            )
        except Exception as error:
            self.logger.error(
                f"Could not validate mamba lock package coverage: {error}"
            )
            return False

    def _validated_production_lock(self) -> dict | None:
        """Return the active platform's valid lock, or fail closed."""
        subdir = utils.platform_subdir()
        if not subdir:
            self.logger.error("Cannot verify production locks on an unknown platform.")
            return None
        locks = self.spec_manager.get_output_data("mamba_locks")
        lock_entry = self._production_lock_for_platform(locks, subdir)
        if lock_entry is None:
            return None
        mamba_spec = self.spec_manager.get_output_data("mamba_spec", "")
        if not self._production_lock_coverage(locks, mamba_spec):
            self.logger.error(
                "A recorded mamba lock does not cover every conda package in out.mamba_spec."
            )
            return None
        return lock_entry

    def _existing_environment_status(self, production_lock: dict | None) -> bool | None:
        """Return existing-environment status, or None when creation is needed."""
        if not self.env_manager.environment_exists(self.resolved_environment_name):
            return None
        if (
            production_lock is not None
            and not self.env_manager.environment_matches_lock(
                self.resolved_environment_name, production_lock
            )
        ):
            return self.logger.error(
                f"Existing environment {self.resolved_environment_name} does not match "
                "the recorded lock. Use --env-delete before reinstalling."
            )
        return self.logger.info(
            f"Environment {self.resolved_environment_name} already exists, skipping re-install. Use --env-delete to remove."
        )

    def _create_loose_environment(
        self, env_name: str, compiled_spec: str, locks: list, subdir: str
    ) -> bool:
        """Create through the transitional solver-driven path."""
        if locks:
            self.logger.warning(
                f"Spec is mamba-locked for {locked_platforms(locks)} but not for this platform "
                f"('{subdir or 'unknown'}'). Falling back to a loose, re-solved "
                "environment; results may drift."
            )
        temp_mamba_spec_file = self.config.output_dir / f"{env_name}-mamba.yml"
        temp_mamba_spec_file.write_text(compiled_spec)
        return self.env_manager.create_environment(env_name, temp_mamba_spec_file)

    def _initialize_environment(self) -> bool:
        """Initialize from a valid lock, or use the legacy loose path."""
        production_lock = None
        if self._production_lock_required():
            production_lock = self._validated_production_lock()
            if production_lock is None:
                return False

        compiled_mamba_spec_str = self.spec_manager.get_output_data("mamba_spec", {})
        if not self.resolved_environment_name or not compiled_mamba_spec_str:
            return self.logger.error(
                "No compiled environment name or mamba spec found. Run --packages-compile first."
            )

        existing_status = self._existing_environment_status(production_lock)
        if existing_status is not None:
            return existing_status

        subdir = utils.platform_subdir()
        locks = self.spec_manager.get_output_data("mamba_locks") or []
        lock_entry = production_lock or lock_for_platform(locks, subdir)
        if lock_entry and self.config.dev:
            self.logger.info(
                f"--dev mode ignores recorded mamba locks; re-solving {self.resolved_environment_name} loosely."
            )
            lock_entry = None
        if lock_entry:
            self.logger.info(
                f"Replaying locked mamba environment for platform '{subdir}' (no re-solve)."
            )
            created = self.env_manager.create_environment_from_lock(
                self.resolved_environment_name, lock_entry
            )
        else:
            created = self._create_loose_environment(
                self.resolved_environment_name,
                compiled_mamba_spec_str,
                locks,
                subdir,
            )
        if not created:
            return False
        if not self._register_environment():
            return False
        return self._copy_spec_to_env()

    def _captured_locks_match_python(self, locks: list) -> bool:
        """Check captured locks against the spec's requested Python version."""
        expected = self.spec_manager.header.get("python_version")
        if all(
            self.env_manager.lock_matches_python_version(entry, expected)
            for entry in locks
        ):
            return True
        self.logger.error(
            f"Refusing to save a mamba lock with Python version incompatible with "
            f"{expected or 'the compiled specification'}."
        )
        return False

    def _validate_captured_locks(self, locks: list) -> bool:
        """Validate a complete lock set before it is saved to the spec."""
        if not valid_lock_list(locks):
            self.logger.error(
                "Refusing to save malformed, duplicate, or non-URL mamba locks."
            )
            return False
        mamba_spec = self.spec_manager.get_output_data("mamba_spec", "")
        if isinstance(mamba_spec, str) and mamba_spec:
            if not self._production_lock_coverage(locks, mamba_spec):
                self.logger.error(
                    "Refusing to save a mamba lock that does not cover out.mamba_spec."
                )
                return False
        return self._captured_locks_match_python(locks)

    def _manage_mamba_lock(self) -> bool:
        """Manage ``out.mamba_locks`` for the current platform.

        With ``--env-lock``: capture the freshly created environment's lock
        (after env creation and *before* pip packages install, so it reflects
        the pure conda state) as a new ``out.mamba_locks`` entry tagged with
        the current platform's subdir; re-locking replaces that platform's
        existing element. Base and mission environments are locked independently.

        Without ``--env-lock``: retire (see ``_retire_mamba_lock``) whatever
        lock this platform has, so a loose curation cannot leave a stale lock
        that later reinstalls would prefer over the loose spec.
        """
        if not self.config.env_lock:
            return self._retire_mamba_lock()
        env_name = self.resolved_environment_name
        subdir = utils.platform_subdir()
        if not subdir:
            return self.logger.error(
                "Could not map this machine to a conda platform subdir; cannot lock."
            )
        lock_entry = self.env_manager.capture_mamba_lock(env_name, subdir)
        if not lock_entry:
            return self.logger.error(
                f"Failed to capture mamba lock for environment {env_name}."
            )
        existing = self.spec_manager.get_output_data("mamba_locks") or []
        locks = lock_entry_replaced(existing, lock_entry)
        if not self._validate_captured_locks(locks):
            return False
        self.logger.info(
            f"Recorded mamba lock for platform '{subdir}' "
            f"({len(lock_entry['packages'])} package locks)."
        )
        return self.spec_manager.revise_and_save(
            self.config.output_dir,
            add_sha256=not self.config.spec_ignore_hash,
            mamba_locks=locks,
        )

    def _retire_mamba_lock(self) -> bool:
        """Drop this architecture's recorded lock during an unlocked curation.

        An unlocked curation just installed and *tested* a loose, re-resolved
        tree. Any lock recorded for this same architecture describes a
        different tree, so replaying it on a later reinstall would diverge the
        environment from the spec's tested state. Locks for other platforms
        are kept: they still faithfully describe those platforms.  When no
        lock exists for this subdir (or any lock exists at all) this is a
        true no-op.
        """
        locks = self.spec_manager.get_output_data("mamba_locks")
        if not locks:
            return True
        subdir = utils.platform_subdir()
        if not subdir:
            self.logger.warning(
                "Spec records mamba locks but this machine's conda subdir is "
                "unknown; leaving recorded locks untouched."
            )
            return True
        remaining = lock_entry_retired(locks, subdir)
        if len(remaining) == len(locks):
            self.logger.debug(
                f"No mamba lock recorded for '{subdir}'; nothing to retire."
            )
            return True
        self.logger.info(
            f"Unlocked curation retiring the mamba lock recorded for this "
            f"platform ('{subdir}'); remaining platforms: {locked_platforms(remaining)}."
        )
        return self.spec_manager.revise_and_save(
            self.config.output_dir,
            add_sha256=not self.config.spec_ignore_hash,
            mamba_locks=remaining,
        )

    def _install_packages(self) -> bool:
        """Unconditionally install packages and test imports."""
        if not self.resolved_environment_name:
            return self.logger.error(
                "No compiled kernel name found. Run --packages-compile first."
            )

        if self.pip_packages:
            if not self.env_manager.install_packages(
                self.resolved_environment_name,
                self.pip_packages,
                self.override_pip_versions_file,
            ):
                return False
        else:
            self.logger.warning("Found no pip requirements to install.")
        return self._copy_spec_to_env()

    def _uninstall_packages(self) -> bool:
        """Unconditionally uninstall pip packages from target environment."""
        if not self.resolved_environment_name:
            return self.logger.error("No kernel name found to uninstall from.")
        return self.env_manager.uninstall_packages(
            self.resolved_environment_name, self.pip_packages
        )

    def _copy_spec_to_env(self) -> bool:
        self.logger.debug("Copying spec to target environment.")
        if not self.resolved_environment_name:
            return self.logger.error("No kernel name found to copy spec to.")
        return self.spec_manager.save_spec(
            self.env_manager.env_live_path(self.resolved_environment_name),
            add_sha256=not self.config.spec_ignore_hash,
        )

    def _save_final_spec(self) -> bool:
        """Overwrite the original spec with the updated spec."""
        self.logger.debug("Updating spec with final results.")
        no_errors = self.spec_manager.save_spec(
            Path(self.config.spec_file).parent,
            add_sha256=not self.config.spec_ignore_hash,
        )
        if self.pantry_shelf.spec_path.exists():
            if not self.spec_manager.save_spec_as(
                self.pantry_shelf.spec_path, add_sha256=not self.config.spec_ignore_hash
            ):
                self.logger.warning("Failed to save spec to pantry shelf.")
        return no_errors

    def _update_spec_sha256(self) -> bool:
        return self.spec_manager.save_spec(
            Path(self.config.spec_file).parent, add_sha256=True
        )

    def _validate_spec_sha256(self) -> bool:
        if self.config.spec_ignore_hash:
            return self.logger.warning(
                "Ignoring spec_sha256 checksum validation. Spec integrity unknown."
            )
        return self.spec_manager.validate_sha256(
            defer_repair=self.config.spec_update_hash
        )

    def _validate_spec(self) -> bool:
        if not self.spec_manager.validate():
            return False
        return self._validate_spec_sha256()

    def _inject_test_env_vars(self) -> None:
        """Inject test-specific environment variables into os.environ."""
        env_vars = self.spec_manager.test_env_vars or {}
        for key, value in env_vars.items():
            resolved = utils.resolve_vars(value, dict(os.environ))
            os.environ[key] = resolved

    def _test_imports(self) -> bool:
        """Unconditionally run import checks if test_imports are defined."""
        if not self.resolved_environment_name:
            return self.logger.error("No environment name found to test imports on.")
        self._inject_test_env_vars()

        if nb_to_imports := self.spec_manager.get_outputs("nb_to_imports"):
            return self.env_manager.test_nb_imports(
                self.resolved_environment_name, nb_to_imports
            )
        else:
            return self.logger.warning("Found no imports to check in spec'd notebooks.")

    def _test_notebooks(self) -> bool:
        """Unconditionally test notebooks matching the configured pattern."""
        if not self.resolved_kname:
            return self.logger.error("No kernel name found to test notebooks on.")
        self._inject_test_env_vars()
        notebook_configs = self.spec_manager.get_outputs("test_notebooks")
        if filtered_notebook_configs := self.tester.filter_notebooks(
            notebook_configs,
            self.config.test_notebooks or self.config.test_all or "",
            self.config.test_notebooks_exclude,
        ):
            return self.tester.test_notebooks(
                self.resolved_kname, filtered_notebook_configs
            )
        else:
            return self.logger.warning(
                "Found no notebooks to test matching inclusion patterns but not exclusion patterns."
            )

    def _reset_spec(self) -> bool:
        return self.spec_manager.reset_spec()

    def _unpack_environment(self) -> bool:
        """Unpack a pre-built environment from the pantry."""
        if not self.resolved_environment_name:
            return self.logger.error("No environment name defined in spec to unpack.")

        if self.pantry_shelf.unpack_environment(
            self.resolved_environment_name,
            self.spec_manager.moniker,
            self.archive_format,
        ):
            return self._register_environment()
        return False

    def _pack_environment(self) -> bool:
        if not self.resolved_environment_name:
            return self.logger.error("No environment name found to pack.")
        return self.pantry_shelf.pack_environment(
            self.resolved_environment_name,
            self.spec_manager.moniker,
            self.archive_format,
        )

    def _delete_environment(self) -> bool:
        """Unregister its kernel and delete the test environment."""
        if not self.resolved_environment_name:
            return self.logger.warning("No kernel name found to delete. Skipping.")

        if is_base_env_name(self.resolved_environment_name) and not getattr(
            self, "_root_target_active", False
        ):
            return self.logger.warning(
                "Skipping base environment deletion and de-registration."
            )

        # unregister_environment is tolerant of a missing kernel spec (it warns and
        # returns True on "not found"), so this branch now only fires for genuine
        # uninstall failures rather than benign reset/cleanup cases.
        if not self._unregister_environment():
            self.logger.warning(
                f"Failed to unregister environment {self.resolved_environment_name}. This can be normal if it was never registered."
            )
        if not self.env_manager.delete_environment(self.resolved_environment_name):
            self.logger.warning(
                f"Failed to delete environment {self.resolved_environment_name}. This can be normal if it never existed."
            )
        return True

    def _env_archive_delete(self) -> bool:
        """Delete the environment and notebook archives from the pantry."""
        self.logger.info("Deleting environment and notebook archives from the pantry.")
        return self.pantry_shelf.delete_code(self.spec_manager.moniker)

    def _env_compact(self) -> bool:
        return self.env_manager.compact()

    def _env_print_name(self) -> bool:
        if self.resolved_environment_name:
            print(self.resolved_environment_name)
            return True
        return self.logger.error("Could not determine environment name.")

    def _env_activate(self) -> bool:
        """Emit a shell snippet that activates the spec's environment by path."""
        from . import activation

        if not self.resolved_environment_name:
            return self.logger.error(
                "Could not determine environment name to activate."
            )
        env_path = self.env_manager.env_live_path(self.resolved_environment_name)
        data_exports = [
            ln for ln in (self.data_wrangler.get_exports() or "").splitlines() if ln
        ]
        self.logger.debug(
            f"Activating environment {env_path} via {self.config.mamba_command}"
        )
        snippet = activation.emit_activation(
            str(self.env_manager.nbw_mm_dir),
            self.config.mamba_command,
            activation.detect_shell(),
            str(env_path),
            name=self.resolved_environment_name,
            extra_exports=data_exports,
        )
        sys.stdout.write(snippet)
        return True

    def _setup_environment(self) -> bool:
        env_vars = self._get_environment_vars()
        env_vars = utils.resolve_env(env_vars)
        for key, value in env_vars.items():
            os.environ[key] = value
            self.logger.debug(
                f"Setting environment '{key}' = '{value}' for wrangler and and notebooks."
            )
        return True

    def _unregister_environment(self) -> bool:
        """Unregister the target environment from Jupyter."""
        if not self.resolved_environment_name:
            return self.logger.error("No environment name found to unregister.")
        root_target = getattr(self, "_root_target_active", False)
        workflows = getattr(getattr(self, "config", None), "workflows", [])
        if root_target and (
            self.env_manager.target_is_temporary or "curation" in workflows
        ):
            self.logger.info("Skipping root curation kernel unregistration.")
            return True
        kernel_name = (
            self.resolved_kname if root_target else self.resolved_environment_name
        )
        return self.env_manager.unregister_environment(kernel_name)

    def _spi_inject_reqs(self) -> bool:
        """Populat the local SPI clone with requirements and info from the spec."""
        if not self.resolved_environment_name:
            return self.logger.error("No environment name found for SPI injection.")
        exports_str = self.data_wrangler.get_exports()
        return self.injector.inject(self.resolved_environment_name, exports_str)

    def _spi_image_test(self) -> bool:
        """Run the image-test script for the current SPI deployment."""
        if not self.deployment_name:
            return self.logger.error("No deployment name resolved from spec.")
        params = self.config.spi_image_test or []
        self.logger.debug(f"image-test parameters: {params}")
        return self.injector.image_test(params)

    def _spi_image_scan(self) -> bool:
        """Run the image-scan script for the current SPI deployment."""
        if not self.deployment_name:
            return self.logger.error("No deployment name resolved from spec.")
        self.logger.debug(f"scanning Docker image for {self.deployment_name}")
        return self.injector.image_scan()

    def _spi_image_name(self) -> bool:
        """Print the image name corresponding to the current spec to stdout."""
        print(self.spec_manager.spi_image_name)
        return True
