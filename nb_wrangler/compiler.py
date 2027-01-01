"""Requirements compilation and dependency resolution."""

import sys
from pathlib import Path
import httpx
from typing import Any
import re

from .config import WranglerConfigurable
from .logger import WranglerLoggable
from .environment import WranglerEnvable
from .constants import TARGET_PACKAGES, PIP_COMPILE_TIMEOUT
from .repository import RepositoryManager
from .spec_manager import SpecManager, kernel_name_to_env_name
from .injector import SpiInjector
from .utils import get_yaml
from . import utils


class RequirementsCompiler(WranglerConfigurable, WranglerLoggable, WranglerEnvable):
    """Compiles and resolves package requirements."""

    def __init__(
        self,
        spec_manager: SpecManager,
        repo_manager: RepositoryManager,
        python_path: str = sys.executable,
    ):
        super().__init__()
        self.spec_manager = spec_manager
        self.repo_manager = repo_manager
        self.python_path = python_path

    @property
    def resolved_environment_name(self) -> str | None:
        """The conda environment name for this compiler's spec.

        Delegate to the spec manager so an explicit ``environment_name`` wins
        over the kernel-derived name and the python3→base mapping remains
        consistent across environment operations.
        """
        return self.spec_manager.environment_name

    def compile_requirements(
        self,
        package_files: list[str],
        output_path: Path,
        override_pip_versions_file: str,
    ) -> bool:
        """Compile requirements files into pinned versions,  outputs
        the result to a file at `output_path` and then loads the
        output and returns a list of package versions for insertion
        into other commands and specs.
        """
        if not package_files:
            return self.logger.warning("No package list to resolve versions for.")

        self.logger.info(
            "Compiling combined pip requirements to determine package versions "
        )

        if "uv pip" in str(self.config.pip_command):
            if not self._run_uv_compile(
                output_path, package_files, override_pip_versions_file
            ):
                return self.logger.error(
                    "========== Failed compiling combined pip requirements with uv =========="
                )
        elif not self._run_pip_compile(
            output_path, package_files, override_pip_versions_file
        ):
            return self.logger.error(
                "========== Failed compiling combined pip requirements with pip =========="
            )
        package_versions = self.read_package_versions([output_path])
        return self.logger.info(
            f"Compiled combined pip requirements to {len(package_versions)} package versions."
        )

    def compile_packages_for_env(
        self, packages: list[str], output_dir: Path
    ) -> list[str] | None:
        """Compile a flat pip list for an arbitrary live environment.

        Reuses the uv/pip compile + ``PIP_COMPILE_TIMEOUT`` machinery of the
        full-spec compile path, writing intermediate files under
        ``output_dir``.  Returns the resolved ``package==version`` lines, or
        ``None`` on failure.
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        req_path = utils.writelines(packages, output_dir / "relock_reqs.txt")
        output_path = output_dir / "relock_compiled.txt"
        if "uv pip" in str(self.config.pip_command):
            ok = self._run_uv_compile(output_path, [str(req_path)], "")
        else:
            ok = self._run_pip_compile(output_path, [str(req_path)], "")
        if not ok:
            return None
        return self.read_package_versions([output_path])

    def _run_uv_compile(
        self,
        output_file: Path,
        requirements_files: list[str],
        override_pip_versions_file: str,
    ) -> bool:
        """Run uv pip compile command to resolve pip package constraints."""
        python_version = self.spec_manager.python_version if self.spec_manager else None
        python_ver = f"--python-version {python_version}" if python_version else ""
        overrides = (
            f"--overrides {override_pip_versions_file}"
            if override_pip_versions_file
            else ""
        )
        isolated_root = self.env_manager.target_prefix is not None
        pip_command = (
            "uv pip"
            if isolated_root
            else re.sub(r"^pip$", r"uv pip ", str(self.config.pip_command))
        )
        python_arg = "" if isolated_root else f"--python {self.python_path}"
        cmd = (
            f"{pip_command} compile --quiet --output-file {str(output_file)} {python_arg}"
            + f" --universal {python_ver}"
            + " --no-header --annotate"
            + f" {overrides}"
        )
        for f in requirements_files:
            cmd += " " + f
        result = self.env_manager.wrangler_run(
            cmd, check=False, timeout=PIP_COMPILE_TIMEOUT
        )
        return self.env_manager.handle_result(
            result, f"{self.config.pip_command} compile failed: "
        )

    def _run_pip_compile(
        self,
        output_file: Path,
        requirements_files: list[str],
        override_pip_versions_file: str,
    ) -> bool:
        """Run classic pip compile command to resolve pip package constraints."""

        if self.env_manager.target_prefix is not None:
            # The target does not exist until the mamba layer is initialized.
            # Use uv's versioned resolver without invoking the caller's Python.
            return self._run_uv_compile(
                output_file, requirements_files, override_pip_versions_file
            )

        # Fix: Build args properly to avoid empty arguments

        if override_pip_versions_file:
            self.logger.warning(
                "Pip cannot compile with overrides because no --overrides switch exists."
            )
            self.logger.warning("Attemptng to switch compilation to uv pip.")
            return self._run_uv_compile(
                output_file, requirements_files, override_pip_versions_file
            )

        base_cmd_parts = [
            str(self.config.pip_command),
            # f"--python {self.python_path}",
            "install",
            # "--quiet",
            "--only-binary=all",
        ]
        cmd_parts = base_cmd_parts.copy()
        for req_file in requirements_files:
            self.logger.debug(f"Added {req_file} to pip compile command.")
            cmd_parts += [f" -r {req_file}"]
        cmd = " ".join(cmd_parts)

        result = self.env_manager.env_run(
            self.resolved_environment_name,
            cmd,
            check=False,
            timeout=PIP_COMPILE_TIMEOUT,
        )
        if not self.env_manager.handle_result(
            result, f"{self.config.pip_command} compile failed: "
        ):
            return False

        cmd = f"{str(self.config.pip_command)} freeze --quiet"
        result = self.env_manager.env_run(
            self.resolved_environment_name,
            cmd,
            check=False,
            timeout=PIP_COMPILE_TIMEOUT,
        )
        if not self.env_manager.handle_result(
            result, f"{self.config.pip_command} freeze failed: "
        ):
            return False
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        lines = [line for line in lines if "@ file:///" not in line]
        print(lines)
        try:
            with output_file.open("w+") as f:
                f.write("\n".join(lines) + "\n")
        except Exception as e:
            return self.logger.exception(
                e, f"Failed writing pip freeze output to '{output_file}'"
            )
        return True

    def consolidate_environment(self, injector: SpiInjector, output_dir: Path) -> tuple[
        str,
        dict[str, Any],
        dict[str, list[str]],
    ]:
        """
        Orchestrates the compilation of the entire environment, including fetching external specs
        and consolidating with other wrangler spec and notebook requirements.

        Returns:
            A tuple containing:
            - Resolved kernel_name
            - final_mamba_spec
            - dict[mamba pkg kind, packages]
        """
        try:
            base_mamba_spec = self._get_base_mamba_spec()
            try:
                kernel_name = self.spec_manager.kernel_name
            except AttributeError:
                # An external environment spec has no kernel name until its
                # first compilation; its mamba name is the initial fallback.
                kernel_name = None
            if not kernel_name:
                kernel_name = base_mamba_spec.get("name")
            if not kernel_name:
                raise ValueError("Could not determine kernel name from Mamba spec.")
            environment_name = kernel_name_to_env_name(kernel_name)
            header_env = self.spec_manager.header.get("environment_name")
            if header_env is not None:
                environment_name = header_env
            if not environment_name:
                environment_name = self.spec_manager.image_name

            # A base-derived mission owns only its own package inputs. The base
            # image supplies the base environment; referenced specs/outputs are
            # not package-solve inputs.
            mission_mode = self.spec_manager.base is not None
            spi_mamba_files = [] if mission_mode else injector.find_spi_mamba_files()

            all_mamba_pkg_map = dict(
                base_mamba_deps=base_mamba_spec.get("dependencies", []),
                extra_mamba_packages=list(self.spec_manager.extra_mamba_packages),
                spi_mamba_packages=self.read_package_versions(spi_mamba_files),
                wrangler_target_packages=TARGET_PACKAGES,
            )
            if not mission_mode:
                all_mamba_pkg_map["common_mamba_packages"] = list(
                    self.spec_manager.common_mamba_packages
                )

            mamba_dep_list = [
                pkg for sublist in sorted(all_mamba_pkg_map.values()) for pkg in sublist
            ]

            final_mamba_spec = dict(base_mamba_spec)
            final_mamba_spec["dependencies"] = mamba_dep_list
            if "channels" not in final_mamba_spec:
                final_mamba_spec["channels"] = ["conda-forge"]
            final_mamba_spec["name"] = environment_name

        except Exception as e:
            return self.logger.exception(
                e, "Failed to consolidate environment definition."
            )
        return (kernel_name, final_mamba_spec, all_mamba_pkg_map)

    def read_package_versions(self, requirements_files: list[Path]) -> list[str]:
        """Read package versions from a list of requirements files omitting blank
        and comment lines.
        """
        package_versions = []
        for req_file in sorted(requirements_files):
            lines = self._read_package_lines(req_file)
            package_versions.extend(lines)
        return sorted(list(set(package_versions)))

    def _read_package_lines(self, requirements_file: Path) -> list[str]:
        """Read package lines from requirements file omitting blank and comment lines.
        Should work with most forms of requirements.txt file,
        input or compiled,  and reduce it to a pure list of package versions.
        """
        lines = []
        with open(requirements_file, "r") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith(("#", "--hash")):
                    lines.append(line)
        return sorted(lines)

    def _get_stripped_packages(self, req_file: str) -> list[str]:
        """Given a package file,  load the package constraints and return
        them as a list of bare constraint-less packages
        """
        stripped_packages = []
        with Path(req_file).open("r") as f:
            for line in f:
                line = line.strip()
                # Strip constraints, pass blank and comment lines
                if not (not line or line.startswith(("#", "--hash"))):
                    package_name = re.split(r"[=<>~!]", line)[0].strip()
                stripped_packages.append(package_name)
        return stripped_packages

    def _strip_versions_from_requirements(
        self, req_data: list[dict[str, list[str]]], output_dir: Path
    ) -> list[str]:
        """Strip version constraints from requirements files and write to temporary files."""
        stripped_files = []
        output_dir.mkdir(parents=True, exist_ok=True)
        for req_file in self.spec_manager.flatten_req_data(req_data):
            stripped_packages = self._get_stripped_packages(req_file)
            path_sig = str(req_file).replace("/", "+")
            stripped_file = (
                output_dir
                / f"stripped_{path_sig}_{utils.sha256_str(str(req_file))[:8]}.txt"
            )
            with stripped_file.open("w") as f:
                f.write("\n".join(stripped_packages) + "\n")
            stripped_files.append(str(stripped_file))
            self.logger.debug(f"Created stripped requirements file: {stripped_file}")

        return stripped_files

    def consolidate_packages(
        self, injector: SpiInjector, output_dir: Path
    ) -> list[dict[str, list[str]]]:
        try:
            # requirements.txt files found in selected repo directories
            notebook_req_data = self.spec_manager.get_requirements_files()
            if self.config.packages_ignore_versions:
                notebook_req_files = self._strip_versions_from_requirements(
                    notebook_req_data, output_dir
                )
                self.logger.debug(
                    "Stripped versions from pip package requirements:",
                    notebook_req_files,
                )
            else:
                notebook_req_files = self.spec_manager.flatten_req_data(
                    notebook_req_data
                )
                self.logger.debug(
                    "Using requirements constraints to resolve dependencies:",
                    notebook_req_files,
                )
            mission_mode = self.spec_manager.base is not None
            if mission_mode or self.config.packages_omit_spi:
                spi_pip_files = []
            else:
                spi_pip_files = [
                    str(filepath) for filepath in injector.find_spi_pip_files()
                ]
            extra_pip_packages_file = utils.writelines(
                self.spec_manager.extra_pip_packages,
                output_dir / "extra_pip_packages.txt",
            )
            pip_file_set = {
                *notebook_req_files,
                *spi_pip_files,
                extra_pip_packages_file,
            }
            if not mission_mode:
                common_pip_packages_file = utils.writelines(
                    self.spec_manager.common_pip_packages,
                    output_dir / "common_pip_packages.txt",
                )
                pip_file_set.add(common_pip_packages_file)
            all_pip_files = sorted(pip_file_set)

            non_mamba_pip_req_list: list[dict[str, list[str]]] = []
            for req_path in all_pip_files:
                non_mamba_pip_req_list.append(
                    {str(req_path): self._read_package_lines(Path(req_path))}
                )

            return non_mamba_pip_req_list

        except Exception as e:
            return self.logger.exception(
                e, "Failed to consolidate pip packages definition."
            )

    def _get_base_mamba_spec(self) -> dict:
        """Determines which of the four methods is used and returns the base mamba spec as a dict."""
        # Method 2: Inline Spec (Concatenated File)
        if self.spec_manager.inline_mamba_spec:
            self.logger.info("Using inline (concatenated) mamba spec.")
            return self.spec_manager.inline_mamba_spec

        # Method 3 & 4: External Spec
        if self.spec_manager.environment_spec:
            spec_def = self.spec_manager.environment_spec
            if "uri" in spec_def:
                uri = spec_def["uri"]
                self.logger.info(f"Using external mamba spec from URI: {uri}")
                return self._load_spec_from_uri(uri)
            if "repo" in spec_def and "path" in spec_def:
                repo = spec_def["repo"]
                path = spec_def["path"]
                self.logger.info(
                    f"Using external mamba spec from repo '{repo}' at path '{path}'."
                )
                # This assumes the repo_manager in the main wrangler class has the repo cloned
                repo_path = self.repo_manager.get_repo_path(repo)
                if not repo_path:
                    raise FileNotFoundError(f"Could not find path for repo '{repo}'.")
                spec_path = repo_path / path
                if not spec_path.exists():
                    raise FileNotFoundError(
                        f"Mamba spec file not found at '{spec_path}'."
                    )
                with spec_path.open("r") as f:
                    return get_yaml().load(f)

        # Method 1: Simple Definition
        if self.spec_manager.python_version:
            self.logger.info(
                f"Using simple definition with python_version={self.spec_manager.python_version}."
            )
            return {
                "name": self.resolved_environment_name,
                "channels": ["conda-forge"],
                "dependencies": [f"python={self.spec_manager.python_version}"],
            }

        raise ValueError("Could not determine base mamba spec. Spec is invalid.")

    def _load_spec_from_uri(self, uri: str) -> dict:
        """Loads a spec from a URI (http, https, or local file path)."""
        if uri.startswith(("http://", "https://")):
            try:
                response = httpx.get(uri, timeout=10)
                response.raise_for_status()
                return get_yaml().load(response.text)
            except Exception as e:
                raise IOError(f"Failed to fetch mamba spec from URL '{uri}': {e}")
        else:
            # Treat as a local file path relative to the main spec file
            spec_path = self.spec_manager.spec_file.parent / uri
            if not spec_path.exists():
                raise FileNotFoundError(f"Mamba spec file not found at '{spec_path}'.")
            with spec_path.open("r") as f:
                return get_yaml().load(f)

    def write_mamba_spec_file(self, filepath: Path, mamba_spec: dict) -> bool:
        """Write mamba spec dictionary to YAML file."""
        try:
            with filepath.open("w+") as f:
                get_yaml().dump(mamba_spec, f)
        except Exception as e:
            return self.logger.exception(e, f"Failed writing mamba spec {filepath}")
        self.logger.debug(f"Wrote mamba spec to '{filepath}'")
        return True
