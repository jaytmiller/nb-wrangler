"""Tests for chained specs (spec 2.6): root_image / base sections."""

from copy import deepcopy
from unittest.mock import MagicMock

from nb_wrangler.config import WranglerConfig, set_args_config

FAKE_OS_DIGEST = "sha256:" + "d" * 64
FAKE_MM_DIGEST = "sha256:" + "e" * 64
FAKE_SPEC_HASH = "a" * 64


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
