"""Tests for idempotent bootstrapping of the nb-wrangler bash wrapper."""

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
NBW_SCRIPT = REPO_ROOT / "nb-wrangler"


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o755)


@pytest.mark.parametrize("mamba_command", ["micromamba", "mamba"])
def test_bootstrap_existing_live_environment_is_noop(tmp_path, mamba_command):
    mm = tmp_path / "live" / "mm"
    environment = mm / "envs" / "nbwrangler"
    (environment / "conda-meta").mkdir(parents=True)
    sentinel = environment / "sentinel"
    sentinel.write_text("keep")

    call_log = tmp_path / "calls.log"
    mamba = mm / "bin" / mamba_command
    _write_executable(
        mamba,
        '#!/usr/bin/env bash\necho "mamba $*" >> "${NBW_TEST_CALL_LOG}"\n',
    )
    # If the guard fails, keep the test offline while demonstrating an install attempt.
    _write_executable(
        tmp_path / "tools" / "curl",
        '#!/usr/bin/env bash\necho "curl $*" >> "${NBW_TEST_CALL_LOG}"\nexit 1\n',
    )

    result = subprocess.run(
        ["bash", str(NBW_SCRIPT), "bootstrap"],
        cwd=tmp_path,
        env={
            "PATH": f"{tmp_path / 'tools'}:/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "NBW_ROOT": str(tmp_path / "live"),
            "NBW_MM": str(mm),
            "NBW_MAMBA_CMD": str(mamba),
            "NBW_WRANGLER_ENV": "nbwrangler",
            "NBW_TEST_CALL_LOG": str(call_log),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert "Warning: nb-wrangler live environment is already installed" in result.stdout
    assert sentinel.read_text() == "keep"
    assert not call_log.exists(), call_log.read_text() if call_log.exists() else ""
