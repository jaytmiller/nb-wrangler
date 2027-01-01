"""Tests for mamba-layer locking (--env-lock, out.mamba_locks).

Locking records fully-resolved package URLs as a list of per-platform entries.
Production reinstall/build replays the active platform's entry verbatim and
fails closed when the lock is missing, malformed, or does not cover the
compiled mamba spec. Development and unlocked curation retain loose solves;
unlocked curation retires only the architecture it just resolved loosely.
Base and mission environments are locked independently.
"""

import copy
from subprocess import CompletedProcess
from unittest.mock import MagicMock

import yaml

from nb_wrangler.config import WranglerConfig, set_args_config
from nb_wrangler.environment import EnvironmentManager


def _platform_subdir(overrides):
    """Return a platform_subdir stand-in always answering *overrides*."""
    return lambda **kwargs: overrides


SAMPLE_PACKAGES = [
    "https://conda.anaconda.org/conda-forge/linux-64/python-3.13.2-h1_0.conda#abc123",
    "https://conda.anaconda.org/conda-forge/noarch/pip-25.0-pyhd8ed1ab_0.conda#def456",
]
SAMPLE_LOCK_TEXT = "@EXPLICIT\n" + "\n".join(SAMPLE_PACKAGES) + "\n"
SAMPLE_LOCK = {
    "platform": "linux-64",
    "locked": "2026-12-01T00:00:00",
    "packages": list(SAMPLE_PACKAGES),
}
OTHER_LOCK = {
    "platform": "osx-arm64",
    "locked": "2026-12-01T00:00:00",
    "packages": [
        "https://conda.anaconda.org/conda-forge/osx-arm64/python-3.13.2-h1_0.conda#aaa"
    ],
}


class TestPlatformSubdir:
    def test_linux_x86(self):
        from nb_wrangler.utils import platform_subdir

        assert platform_subdir("Linux", "x86_64") == "linux-64"

    def test_linux_aarch(self):
        from nb_wrangler.utils import platform_subdir

        assert platform_subdir("Linux", "aarch64") == "linux-aarch64"

    def test_darwin_arm(self):
        from nb_wrangler.utils import platform_subdir

        assert platform_subdir("Darwin", "arm64") == "osx-arm64"

    def test_unknown_platform_is_empty(self):
        from nb_wrangler.utils import platform_subdir

        assert platform_subdir("Windows", "AMD64") == ""


class TestParseRenderExplicit:
    """The @EXPLICIT text <-> per-package list round trip."""

    def test_parse_skips_marker_and_comments(self):
        text = (
            "@EXPLICIT\n"
            "# platform: linux-64\n"
            "\n"
            f"{SAMPLE_PACKAGES[0]}\n"
            f"{SAMPLE_PACKAGES[1]}\n"
        )
        assert EnvironmentManager.parse_explicit_lock(text) == SAMPLE_PACKAGES

    def test_render_rebuilds_explicit_file(self):
        assert EnvironmentManager.render_explicit_lock(SAMPLE_PACKAGES) == (
            "@EXPLICIT\n" + "\n".join(SAMPLE_PACKAGES) + "\n"
        )

    def test_round_trip_is_lossless(self):
        assert (
            EnvironmentManager.parse_explicit_lock(
                EnvironmentManager.render_explicit_lock(SAMPLE_PACKAGES)
            )
            == SAMPLE_PACKAGES
        )

    def test_parse_empty(self):
        assert EnvironmentManager.parse_explicit_lock("") == []


class TestProductionLockValidation:
    def test_rejects_malformed_and_duplicate_locks(self):
        from nb_wrangler.wrangler import valid_lock_list

        missing_timestamp = copy.deepcopy(SAMPLE_LOCK)
        del missing_timestamp["locked"]
        duplicate_packages = copy.deepcopy(SAMPLE_LOCK)
        duplicate_packages["packages"].append(duplicate_packages["packages"][0])
        invalid = [
            None,
            [],
            {},
            [missing_timestamp],
            [duplicate_packages],
            [SAMPLE_LOCK, copy.deepcopy(SAMPLE_LOCK)],
            [{"platform": "linux-64", "packages": ["not-a-lock"]}],
        ]
        for locks in invalid:
            assert valid_lock_list(locks) is False

    def test_lock_must_cover_compiled_conda_dependencies(self):
        spec = "dependencies:\n  - python=3.13\n  - numpy=1.26\n"
        assert EnvironmentManager.lock_covers_spec(SAMPLE_LOCK, spec) is False
        covered = copy.deepcopy(SAMPLE_LOCK)
        covered["packages"].append(
            "https://conda.anaconda.org/conda-forge/linux-64/numpy-1.26.4-h1_0.conda#abc"
        )
        assert EnvironmentManager.lock_covers_spec(covered, spec) is True


class TestEnvironmentLockMethods:
    """EnvironmentManager lock capture and replay against a faked mamba."""

    def _manager(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NBW_MM", str(tmp_path / "mm"))
        set_args_config(WranglerConfig(workflows=[], repos_dir=tmp_path / "repos"))
        em = EnvironmentManager()
        em.logger = MagicMock()
        return em

    def test_capture_returns_structured_entry(self, tmp_path, monkeypatch):
        em = self._manager(tmp_path, monkeypatch)

        def fake_run(command, **kwargs):
            return CompletedProcess(command, 0, stdout=SAMPLE_LOCK_TEXT, stderr="")

        monkeypatch.setattr(em, "wrangler_run", fake_run)
        entry = em.capture_mamba_lock("testenv", "linux-64")
        assert entry["platform"] == "linux-64"
        assert entry["packages"] == SAMPLE_PACKAGES
        assert "locked" in entry

    def test_capture_failure_returns_empty(self, tmp_path, monkeypatch):
        em = self._manager(tmp_path, monkeypatch)

        def fake_run(command, **kwargs):
            return CompletedProcess(command, 1, stdout="", stderr="boom")

        monkeypatch.setattr(em, "wrangler_run", fake_run)
        assert em.capture_mamba_lock("testenv", "linux-64") == {}
        assert em.logger.error.called

    def test_capture_without_packages_refuses_empty_lock(self, tmp_path, monkeypatch):
        em = self._manager(tmp_path, monkeypatch)

        def fake_run(command, **kwargs):
            return CompletedProcess(command, 0, stdout="@EXPLICIT\n", stderr="")

        monkeypatch.setattr(em, "wrangler_run", fake_run)
        assert em.capture_mamba_lock("testenv", "linux-64") == {}
        assert em.logger.error.called

    def test_capture_rejects_status_lines_and_wrong_platform(
        self, tmp_path, monkeypatch
    ):
        em = self._manager(tmp_path, monkeypatch)
        output = (
            "@EXPLICIT\n"
            'List of packages in environment: "/caller/mm"\n'
            + SAMPLE_PACKAGES[0]
            + "\n"
        )
        em.wrangler_run = MagicMock(
            return_value=CompletedProcess([], 0, stdout=output, stderr="")
        )
        assert em.capture_mamba_lock("testenv", "linux-64") == {}

        em.wrangler_run.return_value = CompletedProcess(
            [], 0, stdout=OTHER_LOCK["packages"][0] + "\n", stderr=""
        )
        assert em.capture_mamba_lock("testenv", "linux-64") == {}

    def test_python_version_must_match_requested_version(self):
        assert EnvironmentManager.lock_matches_python_version(SAMPLE_LOCK, "3.13")
        assert EnvironmentManager.lock_matches_python_version(SAMPLE_LOCK, "3.13.2")
        assert not EnvironmentManager.lock_matches_python_version(SAMPLE_LOCK, "3.12")
        assert not EnvironmentManager.lock_matches_python_version(SAMPLE_LOCK, "3.13.3")

    def test_create_from_lock_renders_file_and_replays(self, tmp_path, monkeypatch):
        em = self._manager(tmp_path, monkeypatch)
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return CompletedProcess(command, 0, stdout="", stderr="")

        monkeypatch.setattr(em, "wrangler_run", fake_run)
        assert em.create_environment_from_lock("testenv", SAMPLE_LOCK) is True
        command, _kwargs = calls[0]
        lock_file = em.lock_file_path("testenv", "linux-64")
        assert command[1] == "create"
        assert command[command.index("-n") + 1] == "testenv"
        assert command[command.index("-f") + 1] == str(lock_file)
        # One package per list element must round trip back to @EXPLICIT form.
        assert lock_file.read_text() == SAMPLE_LOCK_TEXT

    def test_existing_environment_verifies_locked_packages(self, tmp_path, monkeypatch):
        em = self._manager(tmp_path, monkeypatch)
        em.wrangler_run = MagicMock(
            return_value=CompletedProcess([], 0, stdout=SAMPLE_LOCK_TEXT, stderr="")
        )
        assert em.environment_matches_lock("testenv", SAMPLE_LOCK) is True

        em.wrangler_run.return_value = CompletedProcess(
            [], 0, stdout=SAMPLE_PACKAGES[0] + "\n", stderr=""
        )
        assert em.environment_matches_lock("testenv", SAMPLE_LOCK) is False


def _fake_wrangler(tmp_path, **config_overrides):
    """A NotebookWrangler shell wired only for _initialize/_lock testing."""
    from nb_wrangler.wrangler import NotebookWrangler
    from nb_wrangler.config import get_args_config

    set_args_config(
        WranglerConfig(
            workflows=[],
            repos_dir=tmp_path / "repos",
            output_dir=tmp_path / "output",
            **config_overrides,
        )
    )
    nw = NotebookWrangler.__new__(NotebookWrangler)
    nw.config = get_args_config()
    nw.logger = MagicMock()
    # Real WranglerLoggable logger.info/warning return True; mirror that so
    # `return self.logger.warning(...)` style guards behave identically.
    nw.logger.warning.return_value = True
    nw.logger.info.return_value = True
    nw.logger.error.return_value = False
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    nw.env_manager = MagicMock()
    nw.env_manager.environment_exists.return_value = False
    nw.env_manager.environment_matches_lock.return_value = True
    nw.env_manager.lock_covers_spec.side_effect = EnvironmentManager.lock_covers_spec
    nw.env_manager.lock_matches_python_version.side_effect = (
        EnvironmentManager.lock_matches_python_version
    )
    nw.spec_manager = MagicMock()
    nw.spec_manager.get_output_data.return_value = None
    nw.spec_manager.header = {}
    nw.spec_manager.image_name = "test-image"
    nw.compiled_kernel_name = "testenv"
    nw._register_environment = MagicMock(return_value=True)
    nw._copy_spec_to_env = MagicMock(return_value=True)
    return nw


class TestLockedEnvironmentInitialization:
    def test_lock_for_current_platform_replays_without_solving(
        self, tmp_path, monkeypatch
    ):
        nw = _fake_wrangler(tmp_path)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "loose spec text",
            "mamba_locks": copy.deepcopy([OTHER_LOCK, SAMPLE_LOCK]),
        }.get(key, default)
        nw.env_manager.create_environment_from_lock.return_value = True

        assert nw._initialize_environment() is True
        nw.env_manager.create_environment_from_lock.assert_called_once_with(
            "testenv", SAMPLE_LOCK
        )
        nw.env_manager.create_environment.assert_not_called()

    def test_lock_for_other_platform_fails_in_production(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, prod=True, env_init=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("osx-arm64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "dependencies:\n  - python=3.13\n",
            "mamba_locks": [SAMPLE_LOCK],
        }.get(key, default)

        assert nw._initialize_environment() is False
        nw.env_manager.create_environment_from_lock.assert_not_called()
        nw.env_manager.create_environment.assert_not_called()
        assert nw.logger.error.called

    def test_nonproduction_other_platform_falls_back_loose(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("osx-arm64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "loose spec text",
            "mamba_locks": [SAMPLE_LOCK],
        }.get(key, default)
        nw.env_manager.create_environment.return_value = True

        assert nw._initialize_environment() is True
        nw.env_manager.create_environment_from_lock.assert_not_called()
        nw.env_manager.create_environment.assert_called_once()
        (written_file,) = (
            call_args[0][1]
            for call_args in nw.env_manager.create_environment.call_args_list
        )
        assert written_file.read_text() == "loose spec text"
        assert nw.logger.warning.called

    def test_missing_lock_fails_in_production(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, prod=True, env_init=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "dependencies:\n  - python=3.13\n",
            "mamba_locks": [],
        }.get(key, default)

        assert nw._initialize_environment() is False
        nw.env_manager.create_environment.assert_not_called()
        nw.env_manager.create_environment_from_lock.assert_not_called()

    def test_production_replays_valid_lock(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, prod=True, env_init=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "dependencies:\n  - python=3.13\n",
            "mamba_locks": [SAMPLE_LOCK],
        }.get(key, default)
        nw.env_manager.create_environment_from_lock.return_value = True

        assert nw._initialize_environment() is True
        nw.env_manager.create_environment_from_lock.assert_called_once_with(
            "testenv", SAMPLE_LOCK
        )
        nw.env_manager.create_environment.assert_not_called()

    def test_existing_environment_must_match_production_lock(
        self, tmp_path, monkeypatch
    ):
        nw = _fake_wrangler(tmp_path, prod=True, env_init=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "dependencies:\n  - python=3.13\n",
            "mamba_locks": [SAMPLE_LOCK],
        }.get(key, default)
        nw.env_manager.environment_exists.return_value = True
        nw.env_manager.environment_matches_lock.return_value = False

        assert nw._initialize_environment() is False
        nw.env_manager.create_environment_from_lock.assert_not_called()
        assert nw.logger.error.called

    def test_dev_mode_ignores_recorded_locks(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, dev=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "loose spec text",
            "mamba_locks": [SAMPLE_LOCK],
        }.get(key, default)
        nw.env_manager.create_environment.return_value = True

        assert nw._initialize_environment() is True
        nw.env_manager.create_environment_from_lock.assert_not_called()
        assert nw.env_manager.create_environment.called


class TestManageMambaLockStep:
    def test_capture_inactive_without_env_lock(self, tmp_path):
        nw = _fake_wrangler(tmp_path)
        assert nw._manage_mamba_lock() is True
        nw.env_manager.capture_mamba_lock.assert_not_called()

    def test_capture_replaces_own_entry_and_keeps_others(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, env_lock=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        stale = {
            "platform": "linux-64",
            "locked": "2020-01-01T00:00:00",
            "packages": ["https://example.invalid/stale.conda#zzz"],
        }
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: (
            copy.deepcopy([OTHER_LOCK, stale]) if key == "mamba_locks" else default
        )
        nw.env_manager.capture_mamba_lock.return_value = copy.deepcopy(SAMPLE_LOCK)
        nw.spec_manager.revise_and_save.return_value = True

        assert nw._manage_mamba_lock() is True
        nw.env_manager.capture_mamba_lock.assert_called_once_with("testenv", "linux-64")
        _args, kwargs = nw.spec_manager.revise_and_save.call_args
        saved = kwargs["mamba_locks"]
        # The linux-64 element was replaced in place; osx-arm64 untouched.
        assert saved == [OTHER_LOCK, SAMPLE_LOCK]

    def test_capture_appends_first_entry_for_platform(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, env_lock=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: (
            copy.deepcopy([OTHER_LOCK]) if key == "mamba_locks" else default
        )
        nw.env_manager.capture_mamba_lock.return_value = copy.deepcopy(SAMPLE_LOCK)
        nw.spec_manager.revise_and_save.return_value = True

        assert nw._manage_mamba_lock() is True
        _args, kwargs = nw.spec_manager.revise_and_save.call_args
        assert kwargs["mamba_locks"] == [OTHER_LOCK, SAMPLE_LOCK]

    def test_base_environment_is_lockable(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, env_lock=True)
        nw.compiled_kernel_name = "python3"  # maps to base
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.env_manager.capture_mamba_lock.return_value = copy.deepcopy(SAMPLE_LOCK)
        nw.spec_manager.revise_and_save.return_value = True

        assert nw._manage_mamba_lock() is True
        nw.env_manager.capture_mamba_lock.assert_called_once_with("base", "linux-64")
        assert nw.spec_manager.revise_and_save.called

    def test_explicit_environment_name_is_used_for_lock_capture(
        self, tmp_path, monkeypatch
    ):
        nw = _fake_wrangler(tmp_path, env_lock=True)
        nw.spec_manager.header["environment_name"] = "mission-env"
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.env_manager.capture_mamba_lock.return_value = copy.deepcopy(SAMPLE_LOCK)
        nw.spec_manager.revise_and_save.return_value = True

        assert nw._manage_mamba_lock() is True
        nw.env_manager.capture_mamba_lock.assert_called_once_with(
            "mission-env", "linux-64"
        )

    def test_capture_rejects_python_version_mismatch(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, env_lock=True)
        nw.spec_manager.header["python_version"] = "3.12"
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.env_manager.capture_mamba_lock.return_value = copy.deepcopy(SAMPLE_LOCK)

        assert nw._manage_mamba_lock() is False
        nw.spec_manager.revise_and_save.assert_not_called()

    def test_capture_rejects_incomplete_package_coverage(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path, env_lock=True)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.side_effect = lambda key, default=None: {
            "mamba_spec": "dependencies:\n  - python=3.13\n  - numpy=1.26\n",
            "mamba_locks": [],
        }.get(key, default)
        nw.env_manager.capture_mamba_lock.return_value = copy.deepcopy(SAMPLE_LOCK)

        assert nw._manage_mamba_lock() is False
        nw.spec_manager.revise_and_save.assert_not_called()


class TestProductionLockPreflight:
    def test_failed_lock_validation_prevents_environment_setup(self):
        from nb_wrangler.wrangler import NotebookWrangler

        nw = NotebookWrangler.__new__(NotebookWrangler)
        nw.config = WranglerConfig(workflows=["reinstall"], prod=True)
        nw.spec_manager = MagicMock()
        nw.spec_manager._production_preflight_required.return_value = False
        nw._apply_dev_mode_defaults = MagicMock()
        nw._production_lock_required = MagicMock(return_value=True)
        nw._validated_production_lock = MagicMock(return_value=None)
        nw._setup_environment = MagicMock()
        nw.logger = MagicMock()

        assert nw._main_uncaught_core() is False
        nw._setup_environment.assert_not_called()


class TestUnlockedCurationRetiresLock:
    """No --env-lock means: never capture, and retire this architecture's lock.

    An unlocked curation resolves and tests a loose tree; leaving this
    architecture's lock entry in place would let a later reinstall replay the
    stale locked tree instead.  Other platforms' entries must survive
    untouched, and a spec with no entry for this platform (or none at all)
    must not trigger a pointless save.
    """

    def test_retires_current_platform_lock_keeps_others(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path)  # env_lock defaults to False
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.return_value = [
            copy.deepcopy(SAMPLE_LOCK),
            copy.deepcopy(OTHER_LOCK),
        ]
        nw.spec_manager.revise_and_save.return_value = True

        assert nw._manage_mamba_lock() is True
        nw.env_manager.capture_mamba_lock.assert_not_called()
        nw.spec_manager.revise_and_save.assert_called_once()
        _args, kwargs = nw.spec_manager.revise_and_save.call_args
        assert kwargs["mamba_locks"] == [OTHER_LOCK]

    def test_retiring_only_lock_saves_empty_list(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        nw.spec_manager.get_output_data.return_value = [copy.deepcopy(SAMPLE_LOCK)]
        nw.spec_manager.revise_and_save.return_value = True

        assert nw._manage_mamba_lock() is True
        _args, kwargs = nw.spec_manager.revise_and_save.call_args
        assert kwargs["mamba_locks"] == []

    def test_no_locks_means_no_save(self, tmp_path):
        nw = _fake_wrangler(tmp_path)
        nw.spec_manager.get_output_data.return_value = None

        assert nw._manage_mamba_lock() is True
        nw.spec_manager.revise_and_save.assert_not_called()

    def test_no_lock_for_current_platform_means_no_save(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("osx-arm64")
        )
        nw.spec_manager.get_output_data.return_value = [copy.deepcopy(SAMPLE_LOCK)]

        assert nw._manage_mamba_lock() is True
        nw.spec_manager.revise_and_save.assert_not_called()

    def test_unknown_platform_leaves_locks_untouched(self, tmp_path, monkeypatch):
        nw = _fake_wrangler(tmp_path)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("")
        )
        nw.spec_manager.get_output_data.return_value = [copy.deepcopy(SAMPLE_LOCK)]

        assert nw._manage_mamba_lock() is True
        nw.spec_manager.revise_and_save.assert_not_called()
        assert nw.logger.warning.called

    def test_retire_end_to_end_with_real_spec(self, tmp_path, monkeypatch):
        """Real SpecManager + real file: unlocked curation removes this
        platform's lock entry from the saved spec and re-stamps the hash."""
        from nb_wrangler.spec_manager import SpecManager

        nw = _fake_wrangler(tmp_path)
        monkeypatch.setattr(
            "nb_wrangler.wrangler.utils.platform_subdir", _platform_subdir("linux-64")
        )
        spec_dict = {
            "image_spec_header": {
                "image_name": "test-image",
                "kernel_name": "test-kernel",
                "deployment_name": "wrangler",
                "python_version": "3.12",
                "valid_on": "2026-01-01",
                "expires_on": "2027-01-01",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.5,
                "spi": {"repo": "https://example.com/spi.git"},
                "nb-wrangler": {"repo": "https://example.com/nbw.git"},
                "date_updated": "2026-01-01T00:00:00",
                "spec_sha256": "",
            },
            "out": {
                "mamba_locks": [copy.deepcopy(SAMPLE_LOCK), copy.deepcopy(OTHER_LOCK)]
            },
        }
        spec_file = tmp_path / "spec.yaml"
        spec_file.write_text(yaml.dump(spec_dict, default_flow_style=False))
        sm = SpecManager()
        assert sm.load_spec(spec_file) is True
        nw.spec_manager = sm

        assert nw._manage_mamba_lock() is True

        saved_spec = nw.config.output_dir / spec_file.name
        reloaded = SpecManager()
        assert reloaded.load_spec(saved_spec) is True
        remaining = reloaded.get_output_data("mamba_locks")
        assert isinstance(remaining, list)
        assert remaining == [OTHER_LOCK]
        # The content change must have produced a *valid* stamped hash.
        assert reloaded.validate_sha256() is True


class TestSpecCarriesLocks:
    """out.mamba_locks must load and validate like any other output field."""

    def test_spec_with_mamba_locks_validates_and_round_trips(self, tmp_path):
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(workflows=[], repos_dir=tmp_path / "repos", spec_file="")
        )
        spec_dict = {
            "image_spec_header": {
                "image_name": "test-image",
                "kernel_name": "test-kernel",
                "deployment_name": "wrangler",
                "python_version": "3.12",
                "valid_on": "2026-01-01",
                "expires_on": "2027-01-01",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.5,
                "spi": {"repo": "https://example.com/spi.git"},
                "nb-wrangler": {"repo": "https://example.com/nbw.git"},
                "date_updated": "2026-01-01T00:00:00",
            },
            "out": {"mamba_locks": [copy.deepcopy(SAMPLE_LOCK)]},
        }
        spec_file = tmp_path / "spec.yaml"
        spec_file.write_text(yaml.dump(spec_dict, default_flow_style=False))
        sm = SpecManager()
        assert sm.load_spec(spec_file) is True
        assert sm.validate() is True
        assert sm.get_output_data("mamba_locks") == [SAMPLE_LOCK]
