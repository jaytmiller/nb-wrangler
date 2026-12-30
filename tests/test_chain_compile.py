"""Focused tests for package-input separation in chained specs."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nb_wrangler.compiler import RequirementsCompiler
from nb_wrangler.config import WranglerConfig, set_args_config
from nb_wrangler.constants import TARGET_PACKAGES


class _FakeInjector:
    """Return sentinel SPI inputs and record whether they were requested."""

    def __init__(self, mamba_files, pip_files):
        self.mamba_files = mamba_files
        self.pip_files = pip_files
        self.mamba_calls = 0
        self.pip_calls = 0

    def find_spi_mamba_files(self):
        self.mamba_calls += 1
        return self.mamba_files

    def find_spi_pip_files(self):
        self.pip_calls += 1
        return self.pip_files


class _ForbiddenReferencedBase:
    """Fail a test if compilation attempts to inspect the referenced base."""

    def __getattribute__(self, name):
        raise AssertionError(f"Referenced base was consulted: {name}")


def _make_compiler(tmp_path, mission=False, root=False, environment_name=None):
    output_dir = tmp_path / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    mamba_req = tmp_path / "spi.mamba"
    pip_req = tmp_path / "spi.pip"
    notebook_req = tmp_path / "notebook-requirements.txt"
    mamba_req.write_text("spi-mamba\n")
    pip_req.write_text("spi-pip\n")
    notebook_req.write_text("notebook-pip\n")

    resolved_environment_name = environment_name or (
        "base" if root else ("mission" if mission else "standalone")
    )
    spec = SimpleNamespace(
        base={"image": {"name": "base:1"}} if mission else None,
        root_image={"name": "debian:13"} if root else None,
        inline_mamba_spec=None,
        environment_spec=None,
        environment_name=resolved_environment_name,
        header={"environment_name": environment_name} if environment_name else {},
        image_name="test-image",
        python_version="3.13",
        kernel_name="python3" if root else ("mission" if mission else "standalone"),
        common_mamba_packages=["common-mamba"],
        extra_mamba_packages=["mission-mamba"],
        common_pip_packages=["common-pip"],
        extra_pip_packages=["mission-pip"],
        get_requirements_files=lambda: [{"notebooks": [str(notebook_req)]}],
        flatten_req_data=lambda _data: [str(notebook_req)],
    )
    set_args_config(
        WranglerConfig(
            workflows=[],
            repos_dir=tmp_path / "repos",
            output_dir=output_dir,
        )
    )
    compiler = RequirementsCompiler(spec, MagicMock())
    injector = _FakeInjector([mamba_req], [pip_req])
    return compiler, injector, notebook_req, output_dir


def _package_lines(contributions):
    return {
        package
        for contribution in contributions
        for packages in contribution.values()
        for package in packages
    }


def test_mission_mamba_excludes_common_and_spi_inputs(tmp_path):
    compiler, injector, _, _ = _make_compiler(tmp_path, mission=True)

    kernel, final_spec, package_map = compiler.consolidate_environment(
        injector, tmp_path / "output"
    )

    assert kernel == "mission"
    assert final_spec["name"] == "mission"
    assert package_map["spi_mamba_packages"] == []
    assert "common_mamba_packages" not in package_map
    dependencies = final_spec["dependencies"]
    assert "mission-mamba" in dependencies
    assert "common-mamba" not in dependencies
    assert "spi-mamba" not in dependencies
    assert set(TARGET_PACKAGES).issubset(dependencies)
    assert injector.mamba_calls == 0


def test_mission_pip_excludes_common_and_spi_inputs(tmp_path):
    compiler, injector, notebook_req, output_dir = _make_compiler(
        tmp_path, mission=True
    )

    contributions = compiler.consolidate_packages(injector, output_dir)

    paths = {next(iter(contribution)) for contribution in contributions}
    assert str(notebook_req) in paths
    assert str(output_dir / "extra_pip_packages.txt") in paths
    assert str(output_dir / "common_pip_packages.txt") not in paths
    assert not (output_dir / "common_pip_packages.txt").exists()
    packages = _package_lines(contributions)
    assert "notebook-pip" in packages
    assert "mission-pip" in packages
    assert "common-pip" not in packages
    assert "spi-pip" not in packages
    assert injector.pip_calls == 0


@pytest.mark.parametrize("root", [False, True], ids=["standalone", "root-base"])
def test_legacy_and_root_base_keep_transitional_inputs(tmp_path, root):
    compiler, injector, _, output_dir = _make_compiler(tmp_path, root=root)

    _, final_spec, package_map = compiler.consolidate_environment(injector, output_dir)
    contributions = compiler.consolidate_packages(injector, output_dir)

    assert package_map["common_mamba_packages"] == ["common-mamba"]
    assert package_map["spi_mamba_packages"] == ["spi-mamba"]
    assert "common-mamba" in final_spec["dependencies"]
    assert "spi-mamba" in final_spec["dependencies"]
    assert injector.mamba_calls == 1
    paths = {next(iter(contribution)) for contribution in contributions}
    assert str(output_dir / "common_pip_packages.txt") in paths
    packages = _package_lines(contributions)
    assert "common-pip" in packages
    assert "spi-pip" in packages
    assert injector.pip_calls == 1


def test_referenced_base_is_never_consulted(tmp_path):
    compiler, injector, _, output_dir = _make_compiler(tmp_path, mission=True)
    compiler.spec_manager._referenced_base_spec = _ForbiddenReferencedBase()

    compiler.consolidate_environment(injector, output_dir)
    compiler.consolidate_packages(injector, output_dir)


def test_chain_compiled_environment_names_are_independent(tmp_path):
    mission, _, _, _ = _make_compiler(tmp_path, mission=True)
    root, _, _, _ = _make_compiler(tmp_path, root=True)

    assert mission._get_base_mamba_spec()["name"] == "mission"
    assert root._get_base_mamba_spec()["name"] == "base"


def test_explicit_environment_name_does_not_rename_kernel(tmp_path):
    compiler, injector, _, output_dir = _make_compiler(
        tmp_path, mission=True, environment_name="mission-env"
    )

    kernel, final_spec, _ = compiler.consolidate_environment(injector, output_dir)

    assert kernel == "mission"
    assert final_spec["name"] == "mission-env"


def test_root_compilation_keeps_python3_kernel_and_base_environment(tmp_path):
    compiler, injector, _, output_dir = _make_compiler(tmp_path, root=True)

    kernel, final_spec, _ = compiler.consolidate_environment(injector, output_dir)

    assert kernel == "python3"
    assert final_spec["name"] == "base"
