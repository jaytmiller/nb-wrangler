"""Environment management for package installation and testing.

The basic model is that micromamba is used to bootstrap and manage
both the curation and target environments.

micromamba is used to install only pre-required mamba packages.
uv is used to manage pip packages in the target environment.

environmentsinstall non-pip Python packages
"""

import os
import json
import shutil
import shlex
import re
import subprocess
import tempfile
import contextlib
import datetime
import stat
from subprocess import CompletedProcess
from pathlib import Path
from typing import Any, Optional
from collections.abc import Callable


from .logger import WranglerLoggable
from .config import WranglerConfigurable

from .spec_manager import is_base_env_name

from .constants import (
    NBW_ROOT,
    NBW_PANTRY,
    NBW_MM,
    NBW_CACHE,
)
from .constants import (
    DEFAULT_TIMEOUT,
    ENV_CREATE_TIMEOUT,
    INSTALL_PACKAGES_TIMEOUT,
    IMPORT_TEST_TIMEOUT,
)
from . import utils


class EnvironmentManager(WranglerConfigurable, WranglerLoggable):
    """Manages Python environment setup and package installation."""

    # Currently limited to uv, older build tools for packages not yet
    # updated to pyproject.toml, and jupyter kernel management packages
    # ipykernel and jupyter.
    # Package definitions moved to constants.py

    # IMPORTANT: see also the nb-wrangler bash script used for bootstrapping
    # the basic nbwrangler environment and inlines the above requirements
    # for CURATOR_PACKAGES.
    # Timeout constants moved to constants.py

    # ------------------------------------------------------------------------------

    def __init__(self):
        super().__init__()
        self.mamba_command = str(self.config.mamba_command)
        self.pip_command = str(self.config.pip_command)
        self._target_prefix: Path | None = None
        self._target_root: Path | None = None
        self._target_is_temporary = False

    def set_target_prefix(
        self,
        prefix: str | Path | None,
        *,
        root: str | Path | None = None,
        temporary: bool = False,
    ) -> None:
        """Set an internal runtime prefix without changing published names."""
        if prefix is None:
            self._target_prefix = None
            self._target_root = None
            self._target_is_temporary = False
            return
        self._target_prefix = Path(prefix)
        self._target_root = Path(root) if root is not None else self._target_prefix
        self._target_is_temporary = temporary

    @property
    def target_prefix(self) -> Path | None:
        return self._target_prefix

    @property
    def target_is_temporary(self) -> bool:
        return self._target_is_temporary

    def _target_selector(self, env_name: str) -> list[str]:
        """Return a prefix selector for an isolated runtime environment."""
        if self._target_prefix is None:
            return []
        return ["-p", str(self.env_live_path(env_name))]

    @property
    def nbw_root_dir(self) -> Path:
        return NBW_ROOT

    # @property
    # def nbw_mm_dir(self) -> Path:
    #     """Determine the micromamba installation directory."""
    #     # Prioritize explicit NBW_MM if set in environment
    #     if "NBW_MM" in os.environ:
    #         path = Path(os.environ["NBW_MM"])
    #         for cmd in ["micromamba", "mamba", "conda"]:
    #             if path.exists() and (path / "bin" / cmd).exists():
    #                 return path
    #     # Fallback to discovery from configured mamba_command
    #     # Ensure we handle the case where mamba_command might be a name or path
    #     cmd_part = self.mamba_command.split(" ")[0]
    #     mamba_path = shutil.which(cmd_part)
    #     if mamba_path is None:
    #         raise RuntimeError(f"Could not find micromamba binary for command: {self.mamba_command}")
    #     return Path(mamba_path).parent.parent

    @property
    def nbw_mm_dir(self) -> Path:
        """Determine the micromamba installation directory.
        CRITICAL: This must rely on configured paths, not discovery,
        to ensure environments are isolated and predictable.
        """
        if self._target_root is not None:
            return self._target_root
        if "NBW_MM" in os.environ:
            return Path(os.environ["NBW_MM"])
        return NBW_MM

    @property
    def nbw_pantry_dir(self) -> Path:
        """Path to the primary pantry directory (first entry in NBW_PANTRY)."""
        return NBW_PANTRY

    @property
    def mm_pkgs_dir(self) -> Path:
        return self.nbw_mm_dir / "pkgs"

    @property
    def nbw_temp_dir(self) -> Path:
        if self._target_root is not None:
            return self._target_root / "temp"
        return self.nbw_root_dir / "temp"

    @property
    def nbw_cache_dir(self) -> Path:
        if self._target_root is not None:
            return self._target_root / "cache"
        return Path(NBW_CACHE)

    def mm_envs_dir(self, env_name: str) -> Path:
        if self._target_prefix is not None:
            if is_base_env_name(env_name):
                return self._target_prefix.parent
            return self.nbw_mm_dir / "envs"
        if self.is_base_env_alias(env_name):
            return self.nbw_mm_dir
        return self.nbw_mm_dir / "envs"

    def env_live_path(self, env_name: str) -> Path:
        if self._target_prefix is not None and is_base_env_name(env_name):
            return self._target_prefix
        if self._target_prefix is None and self.is_base_env_alias(env_name):
            return self.mm_envs_dir(env_name)
        return self.mm_envs_dir(env_name) / env_name

    # ------------------------------------------------------------------------------

    def _condition_cmd(self, cmd: list[str] | tuple[str] | str) -> list[str]:
        """Condition the command into a list of UNIX CLI 'words'.

        If command is already a string,  split it into string "words".
        If it is a list,  make sure every element is a string.
        """
        if isinstance(cmd, (list, tuple)):
            rval = [str(word) for word in cmd]
        elif isinstance(cmd, str):
            rval = shlex.split(cmd)
        else:
            raise TypeError("cmd must be a list or str")
        # self.logger.debug("Conditioning:", repr(cmd), "-->", rval)
        return rval

    def wrangler_run(
        self,
        command: list[str] | tuple[str] | str,
        check=True,
        cwd=None,
        timeout=DEFAULT_TIMEOUT,
        text=True,
        output_mode="separate",
        **extra_parameters,
    ):  # -> str | CompletedProcess[Any] | None:
        """Run a command in the current environment."""
        command = self._condition_cmd(command)
        parameters = dict(
            text=text,
            check=check,
            cwd=str(cwd) if cwd else cwd,
            timeout=timeout,
        )
        if output_mode == "combined":
            parameters.update(
                dict(
                    capture_output=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
            )
        elif output_mode == "separate":
            parameters.update(
                dict(
                    capture_output=True,
                )
            )
        elif output_mode == "uncaught":
            parameters.update(
                dict(
                    capture_output=False,
                    stdout=None,
                    stderr=None,
                    stdin=None,
                )
            )
        else:
            raise ValueError(f"Invalid output_mode value: {output_mode}")
        parameters.update(extra_parameters)
        # Ensure micromamba looks in nb-wrangler's mm directory, not in any
        # system-level MAMBA_ROOT_PREFIX that might be set by a shell init.
        existing_env = parameters.get("env")
        if existing_env is not None:
            parameters["env"] = {
                **existing_env,
                "MAMBA_ROOT_PREFIX": str(self.nbw_mm_dir),
            }
        else:
            parameters["env"] = {
                **os.environ,
                "MAMBA_ROOT_PREFIX": str(self.nbw_mm_dir),
            }
        self.logger.debug(f"Running command with no shell: {command} {parameters}")
        # self.logger.debug(f"For trying it this may work anyway: {' '.join(command)}")
        result = subprocess.run(command, **parameters)
        # self.logger.debug(f"Command output: {result.stdout}")
        if check:
            return result.stdout
        else:
            return result

    def env_run(
        self, environment, command: tuple[str] | list[str] | str, **keys
    ):  # -> str | CompletedProcess[Any] | None:
        """Run a command in the specified environment.

        See EnvironmentManager.run for **keys optional settings.
        """
        command = self._condition_cmd(command)
        if self._target_prefix is not None:
            self.logger.debug(f"Running command in isolated environment: {environment}")
            mm_prefix = [self.mamba_command, "run"] + self._target_selector(environment)
        elif not self.is_base_env_alias(environment):
            self.logger.debug(f"Running command in environment: {environment}")
            mm_prefix = [self.mamba_command, "run", "-n", environment]
        else:
            self.logger.debug(
                f"Running command in base environment for kernel {environment}"
            )
            mm_prefix = []
        return self.wrangler_run(mm_prefix + command, **keys)

    def handle_result(
        self,
        result: CompletedProcess[Any] | str | None,
        fail: str,
        success: str = "",
        error_func: Optional[Callable] = None,
    ) -> bool:
        """Provide standard handling for the check=False case of the xxx_run methods by
        issuing a success info or fail error and returning True or False respectively
        depending on the return code of a subprocess result.

        If either the success or fail log messages (stripped) end in ":" then append
        result.stdout or result.stderr respectively.
        """
        error_func = error_func or self.logger.error
        if not isinstance(result, CompletedProcess):
            raise RuntimeError(f"Expected CompletedProcess, got {type(result)}")
        output = ""
        if result.stderr is not None and result.stderr.strip():
            output += result.stderr.strip()
        if result.stdout is not None and result.stdout.strip():
            output += "\n:::\n" + result.stdout.strip()
        if result.returncode != 0:
            if fail.strip().endswith(":"):
                fail += " " + output
            error_func(fail)
            return False
        else:
            if success.strip():
                self.logger.info(success)
            if success.strip().endswith(":"):
                for line in output.splitlines():
                    if line.strip():
                        self.logger.debug(">> " + line)
            return True

    def create_environment(
        self, env_name: str, micromamba_specfile: Path | None = None
    ) -> bool:
        """Create a new environment."""
        self.logger.info(f"Creating environment: {env_name}")
        if self._target_prefix is not None:
            mm_prefix = [self.mamba_command, "create", "--yes"] + self._target_selector(
                env_name
            )
        else:
            mm_prefix = [self.mamba_command, "create", "--yes", "-n", env_name]
        command = mm_prefix + [
            "-f",
            str(micromamba_specfile),
            "--strict-channel-priority",
        ]
        result = self.wrangler_run(command, check=False, timeout=ENV_CREATE_TIMEOUT)
        return self.handle_result(
            result,
            f"Failed to create environment {env_name}: \n",
            f"Environment {env_name} created. It needs to be registered before JupyterLab will display it as an option:",
        )

    def lock_file_path(self, env_name: str, subdir: str) -> Path:
        """Path of the per-subdir @EXPLICIT lock file we write for an env."""
        return self.mm_envs_dir(env_name) / f"{env_name}-{subdir}.lock"

    @staticmethod
    def parse_explicit_lock(text: str) -> list[str]:
        """Parse @EXPLICIT lock text into its list of package URLs.

        The '@EXPLICIT' marker and any comment lines are format furniture;
        the payload is one fully-resolved package URL (with content hash)
        per line, which the spec records as one list element each.
        """
        packages = []
        for line in (text or "").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("@"):
                continue
            packages.append(stripped)
        return packages

    @staticmethod
    def render_explicit_lock(packages: list[str]) -> str:
        """Round-trip a recorded package-lock list back into @EXPLICIT form.

        mamba consumes explicit locks as a text file whose first line is
        '@EXPLICIT' followed by one package URL per line; this rebuilds
        exactly that from the spec's readable per-package list.
        """
        return "@EXPLICIT\n" + "\n".join(packages) + "\n"

    @staticmethod
    def mamba_spec_package_names(spec_text: str) -> set[str]:
        """Extract conda dependency names from a compiled mamba spec."""
        document = utils.get_yaml().load(spec_text) if spec_text else {}
        if not isinstance(document, dict):
            raise ValueError("Compiled mamba spec must be a mapping")
        dependencies = document.get("dependencies") or []
        if not isinstance(dependencies, list):
            raise ValueError("Compiled mamba spec dependencies must be a list")
        names = set()
        for dependency in dependencies:
            if not isinstance(dependency, str):
                continue  # pip sub-dependencies are installed in the pip layer.
            name = re.split(
                r"(?:==|>=|<=|!=|~=|=|>|<|\s)", dependency.strip(), maxsplit=1
            )[0]
            if name:
                names.add(name)
        return names

    @staticmethod
    def explicit_lock_package_names(packages: list[str]) -> set[str]:
        """Extract package names from fully-resolved conda lock URLs."""
        names = set()
        for package in packages:
            details = utils.explicit_lock_package_details(package)
            if details is not None:
                names.add(details["name"])
        return names

    @staticmethod
    def locked_python_versions(packages: list[str]) -> set[str]:
        """Return Python versions pinned by a package lock."""
        versions = set()
        for package in packages:
            details = utils.explicit_lock_package_details(package)
            if details is not None and details["name"] == "python":
                versions.add(details["version"])
        return versions

    @classmethod
    def lock_covers_spec(cls, lock: dict, spec_text: str) -> bool:
        """Whether a lock contains every conda package named by the spec."""
        packages = lock.get("packages") or []
        platform = lock.get("platform")
        if not isinstance(packages, list) or not packages:
            return False
        if not all(utils.valid_explicit_lock_package(p, platform) for p in packages):
            return False
        required = cls.mamba_spec_package_names(spec_text)
        actual = cls.explicit_lock_package_names(packages)
        return required.issubset(actual)

    @classmethod
    def lock_matches_python_version(cls, lock: dict, expected: object) -> bool:
        """Whether a lock pins the requested Python major/minor/patch version."""
        if expected is None or str(expected).strip() == "":
            return True
        requested = str(expected).strip().lstrip("=").removesuffix(".*")
        if not re.fullmatch(r"\d+(?:\.\d+){0,2}", requested):
            return False
        packages = lock.get("packages") or []
        versions = cls.locked_python_versions(packages)
        if len(versions) != 1:
            return False
        actual = versions.pop().split(".")
        requested_parts = requested.split(".")
        return actual[: len(requested_parts)] == requested_parts

    def capture_mamba_lock(self, env_name: str, subdir: str) -> dict:
        """Serialize the environment's current state as a structured lock entry.

        Returns a dict with ``platform`` (the subdir this lock is valid for),
        ``locked`` (capture timestamp) and ``packages`` (every fully-resolved
        package URL, one element per package) so a follow-on install can
        replay exactly this tree with no re-resolution.  An empty dict means
        capture failed (including a lock that would name no packages).
        """
        command = shlex.split(self.mamba_command) + ["list"]
        command += self._target_selector(env_name) or ["-n", env_name]
        command += ["--explicit"]
        result = self.wrangler_run(command, check=False)
        if not isinstance(result, CompletedProcess) or result.returncode != 0:
            stderr = getattr(result, "stderr", None) or ""
            self.logger.error(f"Failed to capture mamba lock for {env_name}: {stderr}")
            return {}
        packages = self.parse_explicit_lock(result.stdout or "")
        if not packages or len(packages) != len(set(packages)):
            self.logger.error(
                f"Mamba lock capture for {env_name} was empty or contained duplicates."
            )
            return {}
        if not all(utils.valid_explicit_lock_package(p, subdir) for p in packages):
            self.logger.error(
                f"Mamba lock capture for {env_name} contained an invalid package URL "
                f"or platform '{subdir}'."
            )
            return {}
        return {
            "platform": subdir,
            "locked": datetime.datetime.now().isoformat(),
            "packages": packages,
        }

    def environment_matches_lock(self, env_name: str, lock: dict) -> bool:
        """Check that an existing environment contains every locked package."""
        command = shlex.split(self.mamba_command) + ["list"]
        command += self._target_selector(env_name) or ["-n", env_name]
        command += ["--explicit"]
        result = self.wrangler_run(command, check=False)
        if not isinstance(result, CompletedProcess) or result.returncode != 0:
            self.logger.error(f"Failed to inspect existing environment {env_name}.")
            return False
        actual = set(self.parse_explicit_lock(result.stdout or ""))
        missing = set(lock.get("packages") or []) - actual
        if missing:
            self.logger.error(
                f"Existing environment {env_name} is missing {len(missing)} locked packages."
            )
            return False
        return True

    def create_environment_from_lock(self, env_name: str, lock: dict) -> bool:
        """Create an environment by replaying a recorded lock entry verbatim.

        The structured, one-package-per-element lock list is converted back
        into the @EXPLICIT file form mamba consumes.  No solving happens:
        mamba installs exactly the pinned URLs the lock names, which is the
        whole point of locking.
        """
        subdir = lock.get("platform") or utils.platform_subdir()
        packages = lock.get("packages") or []
        if (
            not packages
            or not all(
                utils.valid_explicit_lock_package(package, subdir)
                for package in packages
            )
            or len(packages) != len(set(packages))
        ):
            self.logger.error(f"Refusing to create {env_name} from an invalid lock.")
            return False
        self.logger.info(f"Creating environment from mamba lock: {env_name} ({subdir})")
        path = self.lock_file_path(env_name, subdir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render_explicit_lock(packages))
        command = shlex.split(self.mamba_command) + ["create", "--yes"]
        command += self._target_selector(env_name) or ["-n", env_name]
        command += ["-f", str(path)]
        result = self.wrangler_run(command, check=False, timeout=ENV_CREATE_TIMEOUT)
        return self.handle_result(
            result,
            f"Failed to create environment {env_name} from lock: \n",
            f"Environment {env_name} created from locked packages. It needs to be registered before JupyterLab will display it as an option:",
        )

    def delete_environment(self, env_name: str) -> bool:
        """Delete an existing environment."""
        if self.environment_exists(env_name):
            self.logger.info(f"Deleting environment: {env_name}")
            command = shlex.split(self.mamba_command) + ["env", "remove", "--yes"]
            command += self._target_selector(env_name) or ["-n", env_name]
            result = self.wrangler_run(command, check=False, timeout=ENV_CREATE_TIMEOUT)
            return self.handle_result(
                result,
                f"Failed to delete environment {env_name}: \n",
                f"Environment {env_name} deleted. It's totally gone, file storage reclaimed.",
            )
        else:
            return self.logger.warning(
                f"Skipping --delete-environment for {env_name} wrangler does not believe exists."
            )

    def _get_package_file(
        self, env_name: str, pip_packages: list[str]
    ) -> tuple[int, str]:
        """Strip down package list to omit comment lines so we can count packages.
        Write out the stripped down list to a
        """
        stripped_packages = [
            pkg for pkg in pip_packages if not pkg.strip().startswith("#")
        ]
        req_path = utils.writelines(
            stripped_packages, self.nbw_temp_dir / f"package_reqs_{env_name}.txt"
        )
        return len(stripped_packages), req_path

    def install_packages(
        self, env_name: str, pip_packages: list[str], override_pip_versions_file: str
    ) -> bool:
        """Install the compiled pip package list."""
        if not pip_packages:
            self.logger.info("No pip packages to install.")
            return True

        n_packages, req_path = self._get_package_file(env_name, pip_packages)
        self.logger.info(f"Installing {n_packages} packages to environment {env_name}.")

        overrides = (
            f"--overrides {override_pip_versions_file}"
            if override_pip_versions_file
            else ""
        )
        if overrides:
            pip_cmd = re.sub(r"^pip$", r"uv pip", str(self.config.pip_command))
        else:
            pip_cmd = str(self.config.pip_command)
        cmd = f"{pip_cmd} install -r {req_path} {overrides}"
        result = self.env_run(
            env_name, cmd, check=False, timeout=INSTALL_PACKAGES_TIMEOUT
        )
        return self.handle_result(
            result,
            f"Package installation for {env_name} failed:",
            f"Package installation for {env_name} completed successfully.",
        )

    def uninstall_packages(
        self,
        env_name: str,
        pip_packages: list[str],
    ) -> bool:
        """Uninstall the compiled package lists."""
        if not pip_packages:
            self.logger.info("No pip packages to uninstall.")
            return True

        n_packages, req_path = self._get_package_file(env_name, pip_packages)
        self.logger.info(
            f"Uninstalling {n_packages} packages from environment {env_name}."
        )

        # Uninstall packages
        cmd = f"{self.pip_command} uninstall -r {req_path}"
        result = self.env_run(
            env_name, cmd, check=False, timeout=INSTALL_PACKAGES_TIMEOUT
        )
        return self.handle_result(
            result,
            f"Package un-installation of {env_name} failed:",
            f"Package un-installation of {env_name} completed successfully.",
        )

    def register_environment(
        self,
        env_name: str,
        display_name: str,
        env_vars: dict[str, str],
        kernel_name: str | None = None,
    ) -> bool:
        """Register Jupyter environment for the environment.

        nbwrangler environment should work here since it is modifying
        files under $HOME related to *any* jupyter environment the
        user has.
        """
        env_switches = ""
        for key, value in env_vars.items():
            env_switches += f"--env '{key}' '{value}' "
        registered_name = kernel_name or env_name
        cmd = self._condition_cmd(
            f"python -m ipykernel install --user --name '{registered_name}' --display-name '{display_name}' {env_switches}"
        )
        result = self.env_run(env_name, cmd, check=False)
        return self.handle_result(
            result,
            f"Failed to register environment {env_name} as a jupyter kernel: ",
            f"Registered environment {env_name} as a jupyter kernel making it visible to JupyterLab as '{display_name}'.",
        )

    def _jupyter_kernel_exists(self, env_name: str) -> bool:
        """Return True IFF a Jupyter kernel spec named ``env_name`` is registered.

        This asks Jupyter directly via ``jupyter kernelspec list --json``. It must be
        used instead of ``environment_exists`` for kernel unregister decisions because
        that method only checks whether the *conda environment* exists and says nothing
        about whether its kernel spec was ever installed (or in which data dir). The two
        lookups can disagree, e.g. during --reset-curation where the conda env still
        physically exists but no user-level kernel spec is present to uninstall.
        """
        cmd = "jupyter kernelspec list --json"
        result = self.wrangler_run(cmd, check=False)
        if not isinstance(result, CompletedProcess):
            return False
        if getattr(result, "returncode", 0) != 0:
            return False
        stdout = getattr(result, "stdout", None) or ""
        try:
            specs = json.loads(stdout).get("kernelspecs", {}) if stdout else {}
        except (ValueError, TypeError):
            self.logger.debug(
                f"Could not parse 'jupyter kernelspec list' output for {env_name}."
            )
            return False
        spec_names = {k.lower() for k in specs}
        exists = env_name.lower() in spec_names
        self.logger.debug(
            f"Kernel spec existence check for {env_name.lower()}: {exists} "
            f"(known={list(specs)})."
        )
        return exists

    def unregister_environment(self, env_name: str) -> bool:
        """Unregister Jupyter kernel spec named ``env_name`` if present.

        Reset/cleanup workflows should be tolerant of a missing kernel spec rather than
        failing hard: an environment can legitimately exist without having been
        registered (and can even have failed to register in an earlier run). Previously
        this guarded on whether the *conda env* existed and then unconditionally ran
        ``jupyter kernelspec uninstall``, which fails with "Couldn't find kernel spec(s)"
        whenever registration lived elsewhere or never happened, escalating to a bogus
        ERROR. Now we probe for the actual kernel spec first and skip quietly (as a
        warning) when there is nothing to remove.
        """
        if not self._jupyter_kernel_exists(env_name):
            return self.logger.warning(
                f"Skipping kernel spec uninstall for {env_name} "
                f"(no registered Jupyter kernel with that name). This can be normal "
                f"during --reset-curation when the environment was never registered."
            )
        # Look up the exact registered name (case-sensitive) since Jupyter
        # preserves the case of kernel names as they were registered.
        kernel_name_exact = self._lookup_jupyter_kernel_name(env_name)
        cmd = self._condition_cmd(
            f"jupyter kernelspec uninstall -y {kernel_name_exact}"
        )
        result = self.wrangler_run(cmd, check=False)
        return self.handle_result(
            result,
            f"Failed to unregister Jupyter kernel {env_name}: ",
            f"Unregistered Jupyter kernel {env_name}. Environment {env_name} "
            f"is no longer offered by JupyterLab.",
        )

    def _lookup_jupyter_kernel_name(self, env_name: str) -> str:
        """Look up the exact registered kernel name (case-sensitive) for ``env_name``.

        Jupyter kernelspec list returns kernel names as they were registered, preserving
        case. We do a case-insensitive comparison to find the exact match so that the
        uninstall command uses the correct name.
        """
        cmd = "jupyter kernelspec list --json"
        result = self.wrangler_run(cmd, check=False)
        if not isinstance(result, CompletedProcess):
            return env_name
        stdout = getattr(result, "stdout", None) or ""
        try:
            specs = json.loads(stdout).get("kernelspecs", {}) if stdout else {}
        except (ValueError, TypeError):
            return env_name
        for name in specs:
            if name.lower() == env_name.lower():
                return name
        return env_name

    def environment_exists(self, env_name: str) -> bool:
        """Return True IFF `env_name` exists as a conda/micromamba environment.

        Uses exact name matching against the list of existing environments.
        Conda env names are case-sensitive, so the comparison is case-sensitive.
        """
        self.logger.debug(f"Checking existence of {env_name}.")
        if self._target_prefix is not None:
            expected_path = self.env_live_path(env_name)
            return (expected_path / "conda-meta").is_dir()
        if self.is_base_env_alias(env_name):
            return True
        expected_path = self.env_live_path(env_name)
        self.logger.debug(f"Checking existence of {env_name} at {expected_path}.")
        # Only consider environments within the configured nbw_mm_dir.
        # micromamba env list may report environments from other prefixes
        # (e.g. when NBW_ROOT differs between runs).
        if not expected_path.exists():
            self.logger.debug(
                f"Environment {env_name} does not exist at {expected_path}."
            )
            return False
        self.logger.debug(f"Environment {env_name} exists at {expected_path}.")
        return True

    def get_existing_envs(self) -> list[str]:
        cmd = self.mamba_command + " env list --json"
        try:
            result = self.wrangler_run(cmd, check=True)
        except Exception as e:
            self.logger.exception(
                e,
                "Checking for existence of environment completely failed. See README.md for info on bootstrapping.",
            )
            return []
        if result is None:
            self.logger.error("No result returned from environment check")
            return []
        result_str = result.stdout if hasattr(result, "stdout") else str(result)
        envs = json.loads(result_str)["envs"]
        self.logger.debug(f"Found existing environments: {envs}")
        return envs

    def is_base_env_alias(self, env_name: str) -> bool:
        if is_base_env_name(env_name):
            self.logger.debug(
                f"Environment / kernel {env_name} is assumed to be the base environment."
            )
            return True
        return False

    def compact(self) -> bool:
        """Clear cach directories w/o deleting the top level dir, only
        it's contents.
        """
        try:
            if self.mm_pkgs_dir.exists():
                utils.clear_directory(str(self.mm_pkgs_dir))
            if self.nbw_cache_dir.exists():
                utils.clear_directory(str(self.nbw_cache_dir))
            if self.nbw_temp_dir.exists():
                utils.clear_directory(str(self.nbw_temp_dir))
            self.logger.info(
                "Wrangler compacted successfully, removing install caches, etc."
            )
            return True
        except Exception as e:
            return self.logger.exception(e, f"Failed to compact wrangler: {e}")

    @contextlib.contextmanager
    def test_directory_setup(self, notebook_path: str | Path):
        """Context manager to set up a runtime directory for a notebook test.

        When config.test_isolate_notebook is True (via CLI flag), creates an
        isolated temporary copy of the notebook directory. Otherwise, runs in-place
        using notebook_path's parent as test_dir.
        """
        source_path = os.path.dirname(os.path.abspath(notebook_path))
        if self.config.test_isolate_notebook:
            with tempfile.TemporaryDirectory() as temp_dir:
                test_dir = Path(temp_dir) / "notebook-test"
                shutil.copytree(source_path, test_dir)
                self._prepare_test_directory(source_path, test_dir)
        else:
            test_dir = Path(source_path)
            self._prepare_test_directory(source_path, test_dir)
        self.logger.debug(f"Running {notebook_path} at {test_dir}")
        here = os.getcwd()
        os.chdir(test_dir)
        try:
            yield test_dir
        finally:
            os.chdir(here)

    def _prepare_test_directory(
        self, source_path: str | Path, target_dir: Path
    ) -> None:
        """Prepare an existing target directory for testing.

        Resolves and copies shared modules if config.test_copy_shared is set,
        then chmod's the target directory and its immediate children to S_IRWXU.
        """
        if self.config.test_copy_shared:
            shared_path = self.config.test_copy_shared
            if not os.path.isabs(shared_path):
                shared_path = os.path.join(source_path, shared_path)

            self.logger.info(
                f"Copying shared modules from {shared_path} to {target_dir}"
            )
            utils.copy_shared_modules(shared_path, target_dir)

        os.chmod(target_dir, stat.S_IRWXU)
        for path in target_dir.glob("*"):
            os.chmod(path, stat.S_IRWXU)

    def test_nb_imports(
        self, env_name: str, nb_to_imports: dict[str, list[str]]
    ) -> bool:
        """This code is necessary only because some notebook repos permit notebooks to have
        local .py files in the same dir as the notebook.  Hence to run the notebook correctly,
        one needs to be in the notebook's directory or a copy of it for the .py file to import
        correctly.  The alternative of sticking the nb directory on PYTHONPATH has the problem
        where different notebooks might decide to include "my_requirements.py" and one of them
        will get the wrong version.
        """
        self.logger.info(
            f"Testing imports by notebook for {len(nb_to_imports)} notebooks..."
        )
        no_errors = True
        for i, (notebook, imports) in enumerate(nb_to_imports.items()):
            notebook_include_regex = (
                self.config.test_imports or self.config.test_all or ""
            )
            if not re.search(notebook_include_regex, notebook):
                self.logger.debug(
                    f"Skipping import tests for {notebook} not matching include regex {notebook_include_regex}."
                )
                continue

            try:
                with self.test_directory_setup(notebook):
                    self.logger.info(
                        f"Testing imports for {i} / {len(nb_to_imports)} notebook {notebook}."
                    )
                    no_errors = self.test_imports(env_name, imports) and no_errors
            except Exception as e:
                self.logger.exception(f"Failed due to exception: {e}.")
                no_errors = False
        return no_errors

    def test_imports(self, env_name: str, imports: list[str]) -> bool:
        """Test package imports."""
        self.logger.info(f"Testing {len(imports)} imports")
        failed_imports = []
        for i, import_ in enumerate(imports):
            self.logger.info(f"Testing import {i+1} / {len(imports)}  : {import_}")
            result = self.env_run(
                env_name,
                f"python -c 'import {import_}'",
                check=False,
                timeout=IMPORT_TEST_TIMEOUT,
            )
            succeeded = self.handle_result(
                result,
                f"Failed to import {import_}:",
                # f"Import of {import_} succeeded.",
            )
            if not succeeded:
                failed_imports.append(import_)
        if failed_imports:
            return self.logger.error(
                f"Failed to import {len(failed_imports)}: {failed_imports}"
            )
        else:
            return self.logger.info("All imports succeeded.")

    def cleanup_dead_kernels(self) -> bool:
        """Scan for and remove 'dead' jupyter kernels from the user's registry."""
        self.logger.info("Scanning for and removing dead kernels...")
        kernels_dir = Path.home() / ".local" / "share" / "jupyter" / "kernels"
        if not kernels_dir.is_dir():
            self.logger.debug(
                f"Kernel directory not found at '{kernels_dir}'. Nothing to clean up."
            )
            return True

        no_errors = True
        for kernel_dir in kernels_dir.iterdir():
            if not kernel_dir.is_dir():
                continue

            kernel_json_path = kernel_dir / "kernel.json"
            if not kernel_json_path.exists():
                self.logger.debug(f"No kernel.json in '{kernel_dir}', skipping.")
                continue

            try:
                with open(kernel_json_path, "r") as f:
                    data = json.load(f)

                argv = data.get("argv", [])
                if not argv:
                    self.logger.warning(
                        f"Malformed kernel.json in '{kernel_dir}' (no argv), skipping."
                    )
                    continue

                python_executable = Path(argv[0])
                if not python_executable.exists():
                    self.logger.info(
                        f"Found dead kernel '{kernel_dir.name}' pointing to non-existent python '{python_executable}'. Removing."
                    )
                    shutil.rmtree(kernel_dir)

            except json.JSONDecodeError:
                self.logger.warning(
                    f"Could not parse kernel.json in '{kernel_dir}', skipping."
                )
            except Exception as e:
                self.logger.error(
                    f"An unexpected error occurred while processing '{kernel_dir.name}': {e}"
                )
                no_errors = False

        return no_errors


class WranglerEnvable:
    def __init__(self):
        # print("WranglerEnvable")
        super().__init__()
        self.env_manager = EnvironmentManager()
