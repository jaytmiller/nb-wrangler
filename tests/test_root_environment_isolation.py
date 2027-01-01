"""Focused tests for isolated root-image environment ownership."""

from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import MagicMock

import yaml

import nb_wrangler.environment as env_mod
import nb_wrangler.pantry as pantry_mod
from nb_wrangler.compiler import RequirementsCompiler
from nb_wrangler.config import WranglerConfig, set_args_config
from nb_wrangler.environment import EnvironmentManager
from nb_wrangler.wrangler import NotebookWrangler

PACKAGES = [
    "https://conda.anaconda.org/conda-forge/linux-64/python-3.13.2-h1_0.conda#abc",
    "https://conda.anaconda.org/conda-forge/noarch/pip-25.0-pyhd8ed1ab_0.conda#def",
]
LOCK_TEXT = "@EXPLICIT\n" + "\n".join(PACKAGES) + "\n"
LOCK = {"platform": "linux-64", "locked": "2026-12-01T00:00:00", "packages": PACKAGES}


def _config(tmp_path):
    set_args_config(
        WranglerConfig(
            workflows=[],
            repos_dir=tmp_path / "repos",
            mamba_command="micromamba",
            pip_command="uv pip",
        )
    )


def _manager(tmp_path, root: Path | None = None):
    _config(tmp_path)
    manager = EnvironmentManager()
    manager.logger = MagicMock()
    if root is not None:
        manager.set_target_prefix(root / "envs" / "base", root=root, temporary=True)
    return manager


def _target_wrangler(tmp_path, manager, compiler_manager):
    wrangler = NotebookWrangler.__new__(NotebookWrangler)
    wrangler.spec_manager = SimpleNamespace(root_image={"name": "debian:13"})
    wrangler.env_manager = manager
    wrangler.compiler = SimpleNamespace(env_manager=compiler_manager)
    wrangler._root_target_tempdir = None
    wrangler._root_target_active = False
    wrangler.logger = MagicMock()
    return wrangler


def test_isolated_base_is_absent_until_conda_meta_exists(tmp_path):
    root = tmp_path / "isolated"
    manager = _manager(tmp_path, root)
    prefix = root / "envs" / "base"

    assert manager.env_live_path("base") == prefix
    assert manager.nbw_mm_dir == root
    assert manager.environment_exists("base") is False

    (prefix / "conda-meta").mkdir(parents=True)
    assert manager.environment_exists("base") is True

    manager.set_target_prefix(None)
    assert manager.environment_exists("base") is True  # legacy alias is unchanged


def test_isolated_create_run_and_lock_replay_use_prefix(tmp_path):
    root = tmp_path / "isolated"
    manager = _manager(tmp_path, root)
    prefix = root / "envs" / "base"
    spec = tmp_path / "mamba.yml"
    spec.write_text("dependencies: []\n")
    manager.wrangler_run = MagicMock(
        return_value=CompletedProcess([], 0, stdout="", stderr="")
    )

    assert manager.create_environment("base", spec) is True
    create_cmd = manager.wrangler_run.call_args.args[0]
    assert create_cmd[1:6] == ["create", "--yes", "-p", str(prefix), "-f"]
    assert "-n" not in create_cmd

    manager.env_run("base", "python -c 'import sys'", check=False)
    run_cmd = manager.wrangler_run.call_args.args[0]
    assert run_cmd[1:4] == ["run", "-p", str(prefix)]

    manager.wrangler_run.return_value = CompletedProcess(
        [], 0, stdout=LOCK_TEXT, stderr=""
    )
    assert manager.capture_mamba_lock("base", "linux-64")["packages"] == PACKAGES
    capture_cmd = manager.wrangler_run.call_args.args[0]
    assert capture_cmd[1:4] == ["list", "-p", str(prefix)]

    manager.wrangler_run.return_value = CompletedProcess([], 0, stdout="", stderr="")
    assert manager.create_environment_from_lock("base", LOCK) is True
    replay_cmd = manager.wrangler_run.call_args.args[0]
    assert replay_cmd[1:5] == ["create", "--yes", "-p", str(prefix)]
    lock_file = root / "envs" / "base-linux-64.lock"
    assert replay_cmd[replay_cmd.index("-f") + 1] == str(lock_file)
    assert lock_file.read_text() == LOCK_TEXT


def test_root_target_is_shared_without_changing_logical_names(tmp_path, monkeypatch):
    caller = tmp_path / "caller-mm"
    (caller / "envs").mkdir(parents=True)
    monkeypatch.setenv("NBW_MM", str(caller))
    first = _manager(tmp_path)
    second = _manager(tmp_path)
    wrangler = _target_wrangler(tmp_path, first, second)

    try:
        wrangler._configure_root_environment()
        assert wrangler._root_target_active is True
        assert first.target_prefix == second.target_prefix
        assert first.target_prefix.name == "base"
        assert first.nbw_mm_dir != caller
        assert first.target_is_temporary is True
        assert wrangler.spec_manager.root_image["name"] == "debian:13"
    finally:
        if wrangler._root_target_tempdir is not None:
            wrangler._root_target_tempdir.cleanup()


def test_configured_empty_mm_prefix_is_honored(tmp_path, monkeypatch):
    configured = tmp_path / "configured-mm"
    monkeypatch.setenv("NBW_MM", str(configured))
    first = _manager(tmp_path)
    second = _manager(tmp_path)
    wrangler = _target_wrangler(tmp_path, first, second)

    wrangler._configure_root_environment()
    assert first.target_prefix == configured / "envs" / "base"
    assert first.nbw_mm_dir == configured
    assert first.target_is_temporary is False
    assert wrangler._root_target_tempdir is None


def test_temporary_root_skips_kernel_registration(tmp_path):
    manager = MagicMock()
    manager.target_is_temporary = True
    wrangler = NotebookWrangler.__new__(NotebookWrangler)
    wrangler._root_target_active = True
    wrangler.env_manager = manager
    wrangler.logger = MagicMock()
    wrangler.config = SimpleNamespace(
        data_env_vars_mode="pantry", data_env_vars_no_auto_add=False
    )
    wrangler.compiled_kernel_name = "python3"
    wrangler.spec_manager = MagicMock()
    wrangler.spec_manager.display_name = "Base"
    wrangler.spec_manager.get_resolved_environment_name.return_value = "base"
    wrangler.spec_manager.get_output_data.return_value = {}

    assert wrangler._register_environment() is True
    manager.register_environment.assert_not_called()


def test_configured_root_registers_recorded_kernel_name(tmp_path):
    manager = _manager(tmp_path, tmp_path / "configured")
    manager.set_target_prefix(
        tmp_path / "configured" / "envs" / "base",
        root=tmp_path / "configured",
        temporary=False,
    )
    manager.env_run = MagicMock(
        return_value=CompletedProcess([], 0, stdout="", stderr="")
    )

    assert manager.register_environment("base", "Base", {}, kernel_name="python3")
    assert manager.env_run.call_args.args[0] == "base"
    command = " ".join(manager.env_run.call_args.args[1])
    assert "--name python3" in command


def test_root_uv_compile_does_not_use_caller_python(tmp_path):
    root = tmp_path / "isolated"
    spec = SimpleNamespace(
        root_image={"name": "debian:13"},
        python_version="3.13",
        environment_name="base",
    )
    compiler = RequirementsCompiler(spec, MagicMock(), python_path="/caller/python")
    compiler.env_manager.set_target_prefix(
        root / "envs" / "base", root=root, temporary=True
    )
    compiler.env_manager.wrangler_run = MagicMock(
        return_value=CompletedProcess([], 0, stdout="", stderr="")
    )
    compiler.logger = MagicMock()

    assert compiler._run_uv_compile(tmp_path / "out.txt", ["requirements.txt"], "")
    command = compiler.env_manager.wrangler_run.call_args.args[0]
    assert command.startswith("uv pip compile")
    assert "--python /caller/python" not in command
    assert "--python-version 3.13" in command


def test_real_root_spec_initializes_isolated_target(tmp_path, monkeypatch):
    caller = tmp_path / "caller-mm"
    (caller / "envs").mkdir(parents=True)
    monkeypatch.setenv("NBW_MM", str(caller))
    monkeypatch.setattr(pantry_mod, "NBW_PANTRY_DIRS", [tmp_path / "pantry"])
    monkeypatch.setattr(env_mod, "NBW_ROOT", tmp_path / "nbw-root")
    spec = {
        "image_spec_header": {
            "image_name": "root-test",
            "deployment_name": "unified",
            "kernel_name": "python3",
            "display_name": "Root Test",
            "description": "Root test",
            "python_version": "3.13",
            "valid_on": "2026-01-01",
            "expires_on": "2099-12-31",
        },
        "root_image": {"name": "debian:13", "digest": "sha256:" + "d" * 64},
        "repositories": {},
        "selected_notebooks": {},
        "extra_mamba_packages": [],
        "extra_pip_packages": [],
        "apt_packages": [],
        "system": {
            "spec_version": 2.6,
            "spi": {"repo": "https://example.com/spi.git"},
            "nb-wrangler": {"repo": "https://example.com/nbw.git"},
            "date_updated": "2026-01-01T00:00:00",
        },
        "out": {
            "kernel_name": "python3",
            "mamba_spec": "name: base\\nchannels:\\n  - conda-forge\\ndependencies:\\n  - python=3.13\\n",
            "mamba_locks": [
                {
                    "platform": "linux-64",
                    "locked": "2026-12-01T00:00:00",
                    "packages": PACKAGES,
                }
            ],
        },
    }
    spec_file = tmp_path / "root.yaml"
    spec_file.write_text(yaml.safe_dump(spec, sort_keys=False))
    set_args_config(
        WranglerConfig(
            workflows=["reinstall"],
            spec_file=str(spec_file),
            repos_dir=tmp_path / "repos",
            output_dir=tmp_path / "output",
            spec_ignore_hash=True,
        )
    )

    wrangler = NotebookWrangler()
    try:
        assert wrangler._root_target_active is True
        assert wrangler.env_manager.target_prefix is not None
        assert (
            wrangler.compiler.env_manager.target_prefix
            == wrangler.env_manager.target_prefix
        )
        assert wrangler.spec_manager.kernel_name == "python3"
        assert wrangler.spec_manager.environment_name == "base"
        assert wrangler.env_manager.target_prefix != caller / "envs" / "base"

        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir",
            lambda **kwargs: "linux-64",
        )
        wrangler._copy_spec_to_env = MagicMock(return_value=True)
        wrangler._register_environment = MagicMock(return_value=True)
        wrangler.env_manager.wrangler_run = MagicMock(
            return_value=CompletedProcess([], 0, stdout="", stderr="")
        )
        assert wrangler._initialize_environment() is True
        replay_cmd = wrangler.env_manager.wrangler_run.call_args.args[0]
        assert replay_cmd[1:5] == [
            "create",
            "--yes",
            "-p",
            str(wrangler.env_manager.target_prefix),
        ]
    finally:
        if wrangler._root_target_tempdir is not None:
            wrangler._root_target_tempdir.cleanup()
