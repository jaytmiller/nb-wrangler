"""Version-stability contract for ``nbw --reinstall``.

``--reinstall`` recreates an environment from the *compiled* ``out`` section
of a wrangler spec; it must never re-resolve or float package versions:

* pip packages are installed exactly as recorded (``pkg==version`` lines)
  in ``out.pip_compiler_output``;
* the mamba environment is created from ``out.mamba_spec`` verbatim;
* the workflow refuses to run unless both compiled outputs exist.

These tests pin that contract so a future refactor cannot silently make
reinstalled versions drift away from the spec's ``out`` section.
"""

import subprocess
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import nb_wrangler.environment as env_mod
import nb_wrangler.pantry as pantry_mod
from nb_wrangler.config import WranglerConfig, set_args_config
from nb_wrangler.environment import EnvironmentManager
from nb_wrangler.wrangler import NotebookWrangler

# A realistic compiled pip list as stored in out.pip_compiler_output: exact
# pins, uv/pip-compile "# via" annotation comments, and a PEP 508 marker.
OUT_PIP_COMPILER_OUTPUT = """\
numpy==1.26.4
    # via scipy-stack
pandas==2.1.4
    # via numpy-stack
scipy==1.11.4 ; sys_platform == 'linux'
"""

# The expected requirement lines pip/uv must consume: the out-section pins
# verbatim (annotation comments stripped, nothing re-resolved).
EXPECTED_PIP_REQ_LINES = [
    "numpy==1.26.4",
    "pandas==2.1.4",
    "scipy==1.11.4 ; sys_platform == 'linux'",
]

OUT_MAMBA_SPEC = """\
name: reinstall-test
channels:
  - conda-forge
dependencies:
  - python=3.11.13
  - numpy=1.26.4
"""

SPEC_TEMPLATE = """\
image_spec_header:
  image_name: reinstall-versions-test
  kernel_name: reinstall-test
  deployment_name: wrangler
  display_name: Reinstall Test
  python_version: '3.11'
  valid_on: '2026-01-01'
  expires_on: '2027-01-01'

repositories: {}

system:
  spec_version: '2.4'
  spi:
    repo: https://example.com/spi.git
  nb-wrangler:
    repo: https://example.com/nbw.git
"""


def _out_section(*keys: str) -> str:
    """Render an ``out`` section holding only the named compiled outputs."""
    sections = []
    if "mamba_spec" in keys:
        sections.append("  mamba_spec: |\n" + textwrap.indent(OUT_MAMBA_SPEC, "    "))
    if "pip_compiler_output" in keys:
        sections.append(
            "  pip_compiler_output: |\n"
            + textwrap.indent(OUT_PIP_COMPILER_OUTPUT, "    ")
        )
    if not sections:
        return ""
    return "\nout:\n  kernel_name: reinstall-test\n" + "\n".join(sections)


def _spec_with_out(*keys: str) -> str:
    """A minimal valid wrangler spec whose out section holds *keys*."""
    return SPEC_TEMPLATE + _out_section(*keys)


def _make_wrangler(tmp_path, monkeypatch, spec_text, **config_kwargs):
    """Instantiate NotebookWrangler against *spec_text*, fully sandboxed."""
    monkeypatch.setattr(pantry_mod, "NBW_PANTRY_DIRS", [tmp_path / "pantry"])
    monkeypatch.setattr(env_mod, "NBW_MM", tmp_path / "mm")
    monkeypatch.setattr(env_mod, "NBW_ROOT", tmp_path / "nbw-root")
    monkeypatch.setattr(env_mod, "NBW_CACHE", tmp_path / "cache")
    spec_file = tmp_path / "spec.yaml"
    spec_file.write_text(spec_text)
    set_args_config(
        WranglerConfig(
            workflows=[],
            spec_file=str(spec_file),
            repos_dir=tmp_path / "repos",
            output_dir=tmp_path / "output",
            **config_kwargs,
        )
    )
    return NotebookWrangler()


def _mock_env_manager(wrangler, env_exists=False):
    """Replace wrangler's EnvironmentManager interactions with captors.

    Returns a dict that collects the environment name and package list seen
    by the mocked install/create calls; the mock objects themselves are
    stored under ``create_mock``/``install_mock`` keys for assertions.
    """
    captured: dict = {}
    wrangler.env_manager.environment_exists = MagicMock(return_value=env_exists)
    wrangler.env_manager.wrangler_run = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, "", "")
    )

    def fake_create(env_name, micromamba_specfile):
        captured["env_name"] = env_name
        captured["mamba_file"] = Path(micromamba_specfile).read_text()
        return True

    def fake_install(env_name, pip_packages, override_file):
        captured["env_name"] = env_name
        captured["packages"] = pip_packages
        return True

    create_mock = MagicMock(side_effect=fake_create)
    install_mock = MagicMock(side_effect=fake_install)
    wrangler.env_manager.create_environment = create_mock
    wrangler.env_manager.install_packages = install_mock
    captured["create_mock"] = create_mock
    captured["install_mock"] = install_mock
    return captured


class TestReinstallGate:
    """--reinstall must refuse a spec without the compiled out outputs."""

    def test_no_out_section_refused(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(tmp_path, monkeypatch, _spec_with_out())
        assert wrangler._run_reinstall_spec_workflow() is False

    def test_partial_out_section_refused(self, tmp_path, monkeypatch):
        """One compiled output alone is not enough; both are required."""
        wrangler = _make_wrangler(tmp_path, monkeypatch, _spec_with_out("mamba_spec"))
        assert wrangler._run_reinstall_spec_workflow() is False
        wrangler = _make_wrangler(
            tmp_path, monkeypatch, _spec_with_out("pip_compiler_output")
        )
        assert wrangler._run_reinstall_spec_workflow() is False


class TestPipVersionsFromOutSection:
    """The pip side of --reinstall installs exactly the out-section pins."""

    def test_pip_packages_property_reads_out_section(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(
            tmp_path, monkeypatch, _spec_with_out("pip_compiler_output")
        )
        assert wrangler.pip_packages == OUT_PIP_COMPILER_OUTPUT.splitlines()

    def test_install_packages_receives_exact_out_pins(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(
            tmp_path, monkeypatch, _spec_with_out("pip_compiler_output")
        )
        captured = _mock_env_manager(wrangler)
        assert wrangler._install_packages() is True
        assert captured["env_name"] == "reinstall-test"
        assert captured["packages"] == OUT_PIP_COMPILER_OUTPUT.splitlines()

    def test_package_reqs_file_matches_out_pins(self, tmp_path, monkeypatch):
        """The requirements file handed to pip contains the out pins verbatim."""
        monkeypatch.setattr(env_mod, "NBW_ROOT", tmp_path / "nbw-root")
        set_args_config(WranglerConfig(workflows=[], repos_dir=tmp_path / "repos"))
        em = EnvironmentManager()
        em.logger = MagicMock()

        count, req_path = em._get_package_file(
            "reinstall-test", OUT_PIP_COMPILER_OUTPUT.splitlines()
        )
        assert count == len(EXPECTED_PIP_REQ_LINES)
        assert Path(req_path).read_text().splitlines() == EXPECTED_PIP_REQ_LINES

    def test_install_command_consumes_out_pins(self, tmp_path, monkeypatch):
        """install_packages builds a pip install -r over the out pins."""
        monkeypatch.setattr(env_mod, "NBW_ROOT", tmp_path / "nbw-root")
        set_args_config(WranglerConfig(workflows=[], repos_dir=tmp_path / "repos"))
        em = EnvironmentManager()
        em.logger = MagicMock()
        em.wrangler_run = MagicMock(
            return_value=subprocess.CompletedProcess([], 0, "", "")
        )

        ok = em.install_packages(
            "reinstall-test", OUT_PIP_COMPILER_OUTPUT.splitlines(), ""
        )
        assert ok is True

        command = em.wrangler_run.call_args[0][0]
        assert "install" in command
        req_idx = command.index("-r")
        req_path = Path(command[req_idx + 1])
        assert req_path.read_text().splitlines() == EXPECTED_PIP_REQ_LINES


class TestMambaVersionsFromOutSection:
    """The mamba side of --reinstall uses out.mamba_spec verbatim."""

    def test_create_environment_receives_out_mamba_spec(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(tmp_path, monkeypatch, _spec_with_out("mamba_spec"))
        captured = _mock_env_manager(wrangler)
        assert wrangler._initialize_environment() is True
        assert captured["env_name"] == "reinstall-test"
        assert captured["mamba_file"] == wrangler.spec_manager.get_output_data(
            "mamba_spec"
        )

    def test_existing_environment_skips_creation(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(tmp_path, monkeypatch, _spec_with_out("mamba_spec"))
        captured = _mock_env_manager(wrangler, env_exists=True)
        assert wrangler._initialize_environment() is True
        captured["create_mock"].assert_not_called()
        assert "mamba_file" not in captured


class TestReinstallWorkflowEndToEnd:
    """The whole --reinstall workflow sources versions from the out section."""

    def test_workflow_installs_out_section_versions(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(
            tmp_path,
            monkeypatch,
            _spec_with_out("mamba_spec", "pip_compiler_output"),
        )
        wrangler.spec_manager.add_sha256()  # compiled specs carry a valid hash
        captured = _mock_env_manager(wrangler)

        assert wrangler._run_reinstall_spec_workflow() is True

        # mamba environment created from the out section, verbatim ...
        assert captured["mamba_file"] == wrangler.spec_manager.get_output_data(
            "mamba_spec"
        )
        # ... and the pip side installed exactly the out-section pins.
        assert captured["packages"] == OUT_PIP_COMPILER_OUTPUT.splitlines()

    def test_workflow_refuses_uncompiled_spec(self, tmp_path, monkeypatch):
        wrangler = _make_wrangler(tmp_path, monkeypatch, SPEC_TEMPLATE)
        assert wrangler._run_reinstall_spec_workflow() is False
