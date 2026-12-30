"""Tests for chained specs (spec 2.6): root_image / base sections."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from nb_wrangler.config import WranglerConfig, set_args_config

FAKE_OS_DIGEST = "sha256:" + "d" * 64
FAKE_MM_DIGEST = "sha256:" + "e" * 64
FAKE_SPEC_HASH = "a" * 64
FAKE_COMMIT = "b" * 40


def _root_spec():
    """Minimal valid root (base) spec dict: no repositories by design."""
    return {
        "image_spec_header": {
            "image_name": "unified-2026.1",
            "deployment_name": "unified",
            "kernel_name": "python3",
            "python_version": "3.13",
            "valid_on": "2026-01-01",
            "expires_on": "2099-12-31",
        },
        "root_image": {"name": "debian:13", "digest": FAKE_OS_DIGEST},
        "extra_mamba_packages": [],
        "extra_pip_packages": [],
        "apt_packages": [],
        "system": {
            "spec_version": 2.6,
            "spi": {"repo": "https://example.com/spi.git"},
            "nb-wrangler": {"repo": "https://example.com/nbw.git"},
            "date_updated": "2026-01-01T00:00:00",
        },
    }


def _mission_spec():
    """Minimal valid base-derived (mission) spec dict: no repositories."""
    return {
        "image_spec_header": {
            "image_name": "example-mission",
            "deployment_name": "wrangler",
            "kernel_name": "example",
            "python_version": "3.13",
            "valid_on": "2026-01-01",
            "expires_on": "2027-01-01",
        },
        "base": {
            "spec": {
                "repo": "https://example.com/base-specs.git",
                "ref": "main",
                "path": "specs/unified.yaml",
                "spec_sha256": FAKE_SPEC_HASH,
            },
            "image": {"name": "example/base:1", "digest": FAKE_OS_DIGEST},
        },
        "extra_pip_packages": [],
        "apt_packages": [],
        "system": {
            "spec_version": 2.6,
            "spi": {"repo": "https://example.com/spi.git"},
            "nb-wrangler": {"repo": "https://example.com/nbw.git"},
            "date_updated": "2026-01-01T00:00:00",
        },
    }


def _production_root_spec():
    """Root spec with all production-only pins populated."""
    spec = _root_spec()
    spec["root_image"]["micromamba"] = {
        "name": "mambaorg/micromamba:2.10.0",
        "digest": FAKE_MM_DIGEST,
    }
    spec["system"]["spi"]["ref"] = FAKE_COMMIT
    spec["system"]["nb-wrangler"]["ref"] = FAKE_COMMIT
    return spec


def _production_mission_spec():
    """Mission spec with immutable base and system repository refs."""
    spec = _mission_spec()
    spec["base"]["spec"]["ref"] = FAKE_COMMIT
    spec["system"]["spi"]["ref"] = FAKE_COMMIT
    spec["system"]["nb-wrangler"]["ref"] = FAKE_COMMIT
    return spec


def _stamped_spec(spec):
    """Return a spec stamped using the loader's normalized scalar values."""
    from nb_wrangler import yaml_typed_values
    from nb_wrangler.spec_manager import canonical_spec_sha256

    stamped = deepcopy(spec)
    yaml_typed_values.normalize_value(stamped)
    stamped["system"]["spec_sha256"] = canonical_spec_sha256(stamped)
    return stamped


def _validator_from_spec(tmp_path, spec):
    """Validator over a mock SpecManager carrying the given raw spec dict."""
    from nb_wrangler.spec_manager import SpecManager
    from nb_wrangler.spec_validator import SpecValidator

    set_args_config(
        WranglerConfig(workflows=[], spec_file="", repos_dir=tmp_path / "repos")
    )
    # The configured logger is a process-wide singleton; start each test with
    # clean accumulators so warning/error assertions are meaningful.
    from nb_wrangler.logger import get_configured_logger

    log = get_configured_logger()
    log.errors.clear()
    log.warnings.clear()
    mock_sm = MagicMock()
    mock_sm._spec = spec
    mock_sm.header = spec.get("image_spec_header", {})
    mock_sm.inline_mamba_spec = None
    mock_sm.environment_spec = None
    mock_sm.repositories = spec.get("repositories", {})
    mock_sm.notebook_selections = spec.get("selected_notebooks", {})
    mock_sm.system = spec.get("system", {})
    mock_sm.REQUIRED_KEYWORDS = {
        "image_spec_header": [
            "image_name",
            "kernel_name",
            "deployment_name",
            "python_version",
        ],
        "repositories": [],
        "system": {"spec_version": None, "spi": ["repo"], "nb-wrangler": ["repo"]},
    }
    mock_sm.ALLOWED_KEYWORDS = SpecManager.ALLOWED_KEYWORDS
    mock_sm.config.dev = False
    return SpecValidator(mock_sm)


class TestRootImageSection:
    def test_valid_root_spec_without_repositories(self, tmp_path):
        validator = _validator_from_spec(tmp_path, _root_spec())
        assert validator.validate() is True

    def test_root_image_with_micromamba_valid(self, tmp_path):
        spec = _root_spec()
        spec["root_image"]["micromamba"] = {
            "name": "mambaorg/micromamba:2.10.0",
            "digest": FAKE_MM_DIGEST,
        }
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is True

    def test_bad_digest_format_fails(self, tmp_path):
        spec = _root_spec()
        spec["root_image"]["digest"] = "sha256:not-hex"
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False

    def test_unknown_root_image_keyword_fails(self, tmp_path):
        spec = _root_spec()
        spec["root_image"]["platform"] = "linux/amd64"
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False

    def test_root_image_not_a_dict_fails(self, tmp_path):
        spec = _root_spec()
        spec["root_image"] = "debian:13"
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False


class TestBaseSection:
    def test_valid_mission_spec_without_repositories(self, tmp_path):
        validator = _validator_from_spec(tmp_path, _mission_spec())
        assert validator.validate() is True

    def test_missing_base_image_block_fails(self, tmp_path):
        spec = _mission_spec()
        del spec["base"]["image"]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False

    def test_base_image_bad_digest_fails(self, tmp_path):
        spec = _mission_spec()
        spec["base"]["image"]["digest"] = "deadbeef"
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False

    def test_base_spec_missing_path_fails(self, tmp_path):
        spec = _mission_spec()
        del spec["base"]["spec"]["path"]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False

    def test_base_spec_bad_sha_fails(self, tmp_path):
        spec = _mission_spec()
        spec["base"]["spec"]["spec_sha256"] = "sha256:" + "a" * 64
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False

    def test_unknown_base_keyword_fails(self, tmp_path):
        spec = _mission_spec()
        spec["base"]["override"] = True
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False


class TestChainExclusivity:
    def test_root_and_base_together_fails(self, tmp_path):
        spec = _mission_spec()
        spec["root_image"] = {"name": "debian:13", "digest": FAKE_OS_DIGEST}
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is False


class TestChainVersionGating:
    def test_old_declared_version_still_valid_but_warns(self, tmp_path):
        spec = _root_spec()
        spec["system"]["spec_version"] = 2.5
        validator = _validator_from_spec(tmp_path, spec)
        # Warning only: the content is structurally valid for a 2.6 reader.
        assert validator.validate() is True
        assert any("Chainable spec sections" in w for w in validator.logger.warnings)

    def test_standalone_spec_unaffected_by_chain_rules(self, tmp_path):
        spec = _mission_spec()
        del spec["base"]
        spec["repositories"] = {}
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is True


class TestChainManagerProperties:
    def _manager(self, tmp_path, spec):
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(workflows=[], spec_file="", repos_dir=tmp_path / "repos")
        )
        sm = SpecManager()
        sm._spec = deepcopy(spec)
        return sm

    def test_root_image_property(self, tmp_path):
        sm = self._manager(tmp_path, _root_spec())
        assert sm.root_image["name"] == "debian:13"
        assert sm.base is None
        assert sm.base_image_ref is None

    def test_base_properties(self, tmp_path):
        sm = self._manager(tmp_path, _mission_spec())
        assert sm.root_image is None
        assert sm.base["spec"]["path"] == "specs/unified.yaml"
        assert sm.base_image_ref == f"example/base:1@{FAKE_OS_DIGEST}"

    def test_standalone_has_neither(self, tmp_path):
        spec = _mission_spec()
        del spec["base"]
        sm = self._manager(tmp_path, spec)
        assert sm.root_image is None
        assert sm.base is None
        assert sm.base_image_ref is None


class TestProductionProvenanceRules:
    def test_schema_validation_remains_permissive(self, tmp_path):
        validator = _validator_from_spec(tmp_path, _root_spec())
        assert validator.validate() is True
        assert validator._validate_production() is False

    def test_production_root_accepts_pinned_inputs(self, tmp_path):
        validator = _validator_from_spec(tmp_path, _production_root_spec())
        assert validator._validate_production() is True

    def test_production_rejects_malformed_out_section(self, tmp_path):
        spec = _production_mission_spec()
        spec["out"] = []
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is False

    def test_production_root_requires_micromamba(self, tmp_path):
        spec = _production_root_spec()
        del spec["root_image"]["micromamba"]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is False

    def test_production_mission_requires_immutable_base_pointer(self, tmp_path):
        spec = _production_mission_spec()
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is True

        spec["base"]["spec"]["ref"] = "main"
        assert validator._validate_production() is False

        spec = _production_mission_spec()
        del spec["base"]["spec"]["spec_sha256"]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is False

    def test_standalone_production_behavior_is_unchanged(self, tmp_path):
        spec = _mission_spec()
        del spec["base"]
        spec["repositories"] = {}
        spec["extra_pip_packages"] = ["git+https://example.com/repo.git@main"]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is True
        assert validator._validate_production() is True

    @pytest.mark.parametrize(
        "package",
        [
            "git+https://example.com/org/repo.git@main",
            "git+ssh://git@example.com/org/repo.git@v1",
            "git@example.com:org/repo.git@main",
            "https://example.com/org/repo.git@main",
            "https://example.com/org/repo.git",
        ],
    )
    def test_production_rejects_branch_vcs_packages(self, tmp_path, package):
        spec = _production_mission_spec()
        spec["extra_pip_packages"] = [package]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is False

    def test_production_accepts_commit_vcs_package(self, tmp_path):
        spec = _production_mission_spec()
        commit = "c" * 40
        spec["extra_pip_packages"] = [
            f"git+https://example.com/org/repo.git@{commit}#egg=demo"
        ]
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://raw.githubusercontent.com/org/repo/main/environment.yml",
            "https://github.com/org/repo/blob/main/environment.yml",
            "https://github.com/org/repo/raw/v1/environment.yml",
        ],
    )
    def test_production_rejects_branch_github_urls(self, tmp_path, url):
        spec = _production_mission_spec()
        spec["environment_spec"] = {"uri": url}
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is False

    def test_production_accepts_commit_github_url(self, tmp_path):
        spec = _production_mission_spec()
        commit = "c" * 40
        spec["environment_spec"] = {
            "uri": f"https://raw.githubusercontent.com/org/repo/{commit}/environment.yml"
        }
        validator = _validator_from_spec(tmp_path, spec)
        assert validator._validate_production() is True

    def test_production_checks_repository_and_output_vcs_inputs(self, tmp_path):
        spec = _production_mission_spec()
        spec["repositories"] = {
            "notebooks": {
                "url": "https://example.com/org/notebooks.git",
                "ref": "main",
            }
        }
        assert _validator_from_spec(tmp_path, spec)._validate_production() is False

        spec = _production_mission_spec()
        spec["out"] = {"mamba_spec": "git+https://example.com/repo.git@main"}
        assert _validator_from_spec(tmp_path, spec)._validate_production() is False

        spec = _production_mission_spec()
        spec["refdata_dependencies"] = {
            "remote_data": {"url": "https://example.com/repo.git@main"}
        }
        assert _validator_from_spec(tmp_path, spec)._validate_production() is False

    @staticmethod
    def _base_manager(spec):
        return SimpleNamespace(
            header=spec["image_spec_header"],
            _spec=spec,
            inline_mamba_spec=None,
            environment_spec=None,
        )

    def test_mission_separation_rejects_base_aliases_and_copied_lock(self, tmp_path):
        mission = _production_mission_spec()
        mission["image_spec_header"]["kernel_name"] = "python3"
        base = _production_root_spec()
        base["out"] = {"mamba_locks": [{"platform": "linux", "packages": ["base"]}]}
        mission["out"] = deepcopy(base["out"])
        validator = _validator_from_spec(tmp_path, mission)
        assert validator._validate_mission_separation(self._base_manager(base)) is False

    def test_mission_separation_rejects_copied_lock_only(self, tmp_path):
        mission = _production_mission_spec()
        base = _production_root_spec()
        base["out"] = {"mamba_locks": [{"platform": "linux", "packages": ["base"]}]}
        mission["out"] = deepcopy(base["out"])
        validator = _validator_from_spec(tmp_path, mission)
        assert validator._validate_mission_separation(self._base_manager(base)) is False

    def test_mission_separation_allows_independent_lock(self, tmp_path):
        mission = _production_mission_spec()
        mission["out"] = {
            "mamba_locks": [{"platform": "linux", "packages": ["mission"]}]
        }
        base = _production_root_spec()
        base["out"] = {"mamba_locks": [{"platform": "linux", "packages": ["base"]}]}
        validator = _validator_from_spec(tmp_path, mission)
        assert validator._validate_mission_separation(self._base_manager(base)) is True


class TestProductionPreflightScheduling:
    @pytest.mark.parametrize(
        "workflows, extra, expected",
        [
            (["reinstall"], {"prod": True}, True),
            (["curation"], {}, False),
            (["curation"], {"prod": True}, True),
            (["curation"], {"submit_for_build": True}, True),
            ([], {"prod": True, "spec_validate": True}, False),
            ([], {"prod": True, "spec_name": True}, False),
            ([], {"prod": True, "env_init": True}, True),
            ([], {"prod": True}, False),
            (["reinstall"], {"dev": True}, False),
        ],
    )
    def test_preflight_depends_on_final_mode_and_action(
        self, tmp_path, workflows, extra, expected
    ):
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(
                workflows=workflows,
                repos_dir=tmp_path / "repos",
                **extra,
            )
        )
        sm = SpecManager()
        sm._spec = _production_mission_spec()
        assert sm._production_preflight_required() is expected

    def test_standalone_spec_does_not_request_chain_preflight(self, tmp_path):
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(workflows=["reinstall"], repos_dir=tmp_path / "repos")
        )
        sm = SpecManager()
        sm._spec = _mission_spec()
        del sm._spec["base"]
        assert sm._production_preflight_required() is False

    @pytest.mark.parametrize(
        "initial_dev, initial_prod, override, expected_dev, expected_required",
        [
            (True, False, "--prod", False, True),
            (False, True, "--dev", True, False),
        ],
    )
    def test_mode_defaults_are_resolved_before_preflight_check(
        self,
        tmp_path,
        monkeypatch,
        initial_dev,
        initial_prod,
        override,
        expected_dev,
        expected_required,
    ):
        from nb_wrangler.spec_manager import SpecManager
        from nb_wrangler.wrangler import NotebookWrangler

        config = WranglerConfig(
            workflows=["reinstall"],
            dev=initial_dev,
            prod=initial_prod,
            repos_dir=tmp_path / "repos",
        )
        set_args_config(config)
        sm = SpecManager()
        sm._spec = _production_mission_spec()
        wrangler = NotebookWrangler.__new__(NotebookWrangler)
        wrangler.config = config
        wrangler.spec_manager = sm
        wrangler.logger = MagicMock()
        monkeypatch.setenv("NBW_OVERRIDES_MODE", override)

        wrangler._apply_dev_mode_defaults()

        assert config.dev is expected_dev
        assert sm._production_preflight_required() is expected_required

    def test_failed_preflight_prevents_environment_setup_and_steps(self):
        from nb_wrangler.wrangler import NotebookWrangler

        wrangler = NotebookWrangler.__new__(NotebookWrangler)
        wrangler.config = WranglerConfig(workflows=[], prod=True)
        wrangler.spec_manager = MagicMock()
        wrangler.spec_manager._production_preflight_required.return_value = True
        wrangler.spec_manager._validate_chain_provenance.return_value = False
        wrangler._apply_dev_mode_defaults = MagicMock()
        wrangler._setup_environment = MagicMock()
        wrangler._run_explicit_steps = MagicMock()
        wrangler.repo_manager = MagicMock()
        wrangler.registry_manager = MagicMock()
        wrangler.logger = MagicMock()

        assert wrangler._main_uncaught_core() is False
        wrangler._setup_environment.assert_not_called()
        wrangler._run_explicit_steps.assert_not_called()

    def test_validation_only_run_does_not_call_provenance(self):
        from nb_wrangler.wrangler import NotebookWrangler

        wrangler = NotebookWrangler.__new__(NotebookWrangler)
        wrangler.config = WranglerConfig(workflows=[], prod=True, spec_validate=True)
        wrangler.spec_manager = MagicMock()
        wrangler.spec_manager._production_preflight_required.return_value = False
        wrangler._apply_dev_mode_defaults = MagicMock()
        wrangler._setup_environment = MagicMock(return_value=True)
        wrangler._run_explicit_steps = MagicMock(return_value=True)
        wrangler.repo_manager = MagicMock()
        wrangler.registry_manager = MagicMock()
        wrangler.logger = MagicMock()

        assert wrangler._main_uncaught_core() is True
        wrangler.spec_manager._validate_chain_provenance.assert_not_called()


class TestReferencedBaseProvenance:
    repo_url = "https://example.com/base-specs.git"

    @staticmethod
    def _write_spec(path, spec):
        from nb_wrangler import utils

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(utils.yaml_dumps(spec))

    def _make_valid(self, tmp_path):
        from nb_wrangler.spec_manager import SpecManager

        repo_dir = tmp_path / "repos" / "base-specs"
        base_file = repo_dir / "specs" / "base.yaml"
        base = _stamped_spec(_production_root_spec())
        base_hash = base["system"]["spec_sha256"]
        self._write_spec(base_file, base)

        mission = _production_mission_spec()
        mission["base"]["spec"]["repo"] = self.repo_url
        mission["base"]["spec"]["path"] = "specs/base.yaml"
        mission["base"]["spec"]["spec_sha256"] = base_hash
        mission = _stamped_spec(mission)
        mission_file = tmp_path / "mission.yaml"
        self._write_spec(mission_file, mission)

        set_args_config(
            WranglerConfig(
                workflows=["reinstall"],
                prod=True,
                spec_file=str(mission_file),
                repos_dir=tmp_path / "repos",
            )
        )
        sm = SpecManager.load_and_validate(str(mission_file))
        assert sm is not None

        repo_manager = MagicMock()
        repo_manager.setup_repos.return_value = {self.repo_url: FAKE_COMMIT}
        repo_manager.get_repo_path.return_value = str(repo_dir)
        repo_manager.is_clean.return_value = True
        registry_manager = MagicMock()
        registry_manager._verify_image_digest.return_value = True
        return sm, repo_manager, registry_manager, repo_dir, base_file, mission_file

    def _reload_mission(self, tmp_path, mission_file, **extra):
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(
                workflows=["reinstall"],
                prod=True,
                spec_file=str(mission_file),
                repos_dir=tmp_path / "repos",
                **extra,
            )
        )
        sm = SpecManager.load_and_validate(str(mission_file))
        assert sm is not None
        return sm

    def test_loads_and_verifies_referenced_base(self, tmp_path):
        sm, repo, registry, _, _, _ = self._make_valid(tmp_path)
        assert sm._validate_chain_provenance(repo, registry) is True
        assert sm._referenced_base_spec is not None
        repo.setup_repos.assert_called_once_with(
            [self.repo_url],
            floating_mode=False,
            repo_refs={self.repo_url: FAKE_COMMIT},
        )
        registry._verify_image_digest.assert_called_once_with(
            sm.base_image_ref, sm.base["image"]["digest"]
        )

    def test_stale_mission_hash_fails_before_repository_setup(self, tmp_path):
        sm, repo, registry, _, _, mission_file = self._make_valid(tmp_path)
        mission = sm.to_dict()
        mission["system"]["spec_sha256"] = "0" * 64
        self._write_spec(mission_file, mission)
        sm = self._reload_mission(tmp_path, mission_file)

        assert sm._validate_chain_provenance(repo, registry) is False
        repo.setup_repos.assert_not_called()
        registry._verify_image_digest.assert_not_called()

    def test_update_hash_defers_only_mission_hash_repair(self, tmp_path):
        sm, repo, registry, _, _, mission_file = self._make_valid(tmp_path)
        mission = sm.to_dict()
        mission["system"]["spec_sha256"] = "0" * 64
        self._write_spec(mission_file, mission)
        sm = self._reload_mission(tmp_path, mission_file, spec_update_hash=True)

        assert sm._validate_chain_provenance(repo, registry) is True
        registry._verify_image_digest.assert_called_once()

    def test_rejects_base_pointer_hash_mismatch(self, tmp_path):
        sm, repo, registry, _, _, mission_file = self._make_valid(tmp_path)
        mission = sm.to_dict()
        mission["base"]["spec"]["spec_sha256"] = "0" * 64
        self._write_spec(mission_file, _stamped_spec(mission))
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(
                workflows=["reinstall"],
                prod=True,
                spec_file=str(mission_file),
                repos_dir=tmp_path / "repos",
            )
        )
        sm = SpecManager.load_and_validate(str(mission_file))
        assert sm._validate_chain_provenance(repo, registry) is False
        registry._verify_image_digest.assert_not_called()

    def test_missing_optional_base_stored_hash_uses_pointer_verification(
        self, tmp_path
    ):
        sm, repo, registry, _, base_file, _ = self._make_valid(tmp_path)
        self._write_spec(base_file, _production_root_spec())
        assert sm._validate_chain_provenance(repo, registry) is True
        registry._verify_image_digest.assert_called_once()

    def test_rejects_stale_optional_base_stored_hash(self, tmp_path):
        sm, repo, registry, _, base_file, _ = self._make_valid(tmp_path)
        base_spec = _stamped_spec(_production_root_spec())
        base_spec["system"]["spec_sha256"] = "0" * 64
        self._write_spec(base_file, base_spec)
        assert sm._validate_chain_provenance(repo, registry) is False
        registry._verify_image_digest.assert_not_called()

    def test_rejects_dirty_base_checkout(self, tmp_path):
        sm, repo, registry, _, _, _ = self._make_valid(tmp_path)
        repo.is_clean.return_value = False
        assert sm._validate_chain_provenance(repo, registry) is False
        registry._verify_image_digest.assert_not_called()

    def test_rejects_base_head_mismatch(self, tmp_path):
        sm, repo, registry, _, _, _ = self._make_valid(tmp_path)
        repo.setup_repos.return_value = {self.repo_url: "0" * 40}
        assert sm._validate_chain_provenance(repo, registry) is False
        registry._verify_image_digest.assert_not_called()

    def test_rejects_unsafe_path_before_loading_spec(self, tmp_path):
        sm, repo, registry, _, _, mission_file = self._make_valid(tmp_path)
        mission = sm.to_dict()
        mission["base"]["spec"]["path"] = "credentials.yaml"
        self._write_spec(mission_file, _stamped_spec(mission))
        from nb_wrangler.spec_manager import SpecManager

        set_args_config(
            WranglerConfig(
                workflows=["reinstall"],
                prod=True,
                spec_file=str(mission_file),
                repos_dir=tmp_path / "repos",
            )
        )
        sm = SpecManager.load_and_validate(str(mission_file))
        with patch.object(SpecManager, "load_spec") as load_spec:
            assert sm._validate_chain_provenance(repo, registry) is False
            load_spec.assert_not_called()
        repo.setup_repos.assert_not_called()
        registry._verify_image_digest.assert_not_called()

    @pytest.mark.parametrize(
        "relative",
        [
            "../outside.yaml",
            "/tmp/outside.yaml",
            ".env",
            ".env.yaml",
            "credentials.yaml",
            "secrets/base.yaml",
            ".git/config.yaml",
            "id_rsa.yaml",
        ],
    )
    def test_safe_path_rejects_traversal_and_sensitive_names(self, tmp_path, relative):
        from nb_wrangler.spec_manager import SpecManager

        with pytest.raises(ValueError):
            SpecManager._safe_referenced_spec_path(tmp_path, relative)

    def test_safe_path_rejects_symlink_escape(self, tmp_path):
        from nb_wrangler.spec_manager import SpecManager

        repo = tmp_path / "repo"
        repo.mkdir()
        outside = tmp_path / "outside.yaml"
        outside.write_text("safe test fixture\n")
        (repo / "link.yaml").symlink_to(outside)
        with pytest.raises(ValueError):
            SpecManager._safe_referenced_spec_path(repo, "link.yaml")

    def test_safe_path_allows_normal_yaml(self, tmp_path):
        from nb_wrangler.spec_manager import SpecManager

        repo = tmp_path / "repo"
        repo.mkdir()
        spec = repo / "base.yaml"
        spec.write_text("image_spec_header: {}\n")
        assert (
            SpecManager._safe_referenced_spec_path(repo, "base.yaml") == spec.resolve()
        )
