"""Tests for asset-section validation (spec 2.7: kinds, pins, metadata)."""

from unittest.mock import MagicMock

from nb_wrangler.config import WranglerConfig, set_args_config

FAKE_SHA = "a" * 64


def _spec_with_assets(assets, spec_version=2.7):
    return {
        "image_spec_header": {
            "image_name": "test",
            "kernel_name": "test-env",
            "deployment_name": "wrangler",
            "python_version": "3.12",
        },
        "repositories": {},
        "extra_pip_packages": [],
        "apt_packages": [],
        "assets": assets,
        "system": {
            "spec_version": spec_version,
            "spi": {"repo": "https://example.com/spi.git"},
            "nb-wrangler": {"repo": "https://example.com/nbw.git"},
            "date_updated": "2026-01-01T00:00:00",
        },
    }


def _validator_from_spec(tmp_path, spec):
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
    mock_sm.repositories = {}
    mock_sm.notebook_selections = {}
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


class TestValidAssets:
    def test_repo_asset_validates(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "ref": "main",
                    "source": "data/",
                    "destination": "/opt/app/data",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is True

    def test_repo_asset_with_metadata_validates(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "source": "tool.sh",
                    "destination": "/usr/local/bin/tool.sh",
                    "owner": "root",
                    "group": "root",
                    "mode": "0755",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is True

    def test_inline_asset_validates(self, tmp_path):
        spec = _spec_with_assets(
            [{"inline": "hello\n", "destination": "/opt/environments/hello.sh"}]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is True

    def test_uri_asset_with_pin_validates(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "uri": "https://example.com/payload.bin",
                    "sha256": FAKE_SHA,
                    "destination": "/opt/payload.bin",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is True


class TestInvalidAssets:
    def test_two_kinds_fails(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "source": "x",
                    "uri": "https://example.com/y",
                    "sha256": FAKE_SHA,
                    "destination": "/opt/y",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_repo_asset_missing_source_fails(self, tmp_path):
        spec = _spec_with_assets(
            [{"repo": "https://example.com/repo.git", "destination": "/opt/x"}]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_uri_without_sha256_fails(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "uri": "https://example.com/payload.bin",
                    "destination": "/opt/payload.bin",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_bad_mode_fails(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "source": "x",
                    "destination": "/opt/x",
                    "mode": "9999",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_bad_owner_fails(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "source": "x",
                    "destination": "/opt/x",
                    "owner": "not a user!",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_grouped_parent_without_repo_fails(self, tmp_path):
        spec = _spec_with_assets(
            [{"items": [{"source": "a", "destination": "/opt/a"}]}]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_non_dict_asset_entry_fails(self, tmp_path):
        spec = _spec_with_assets(["just-a-string"])
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_assets_not_a_list_fails(self, tmp_path):
        spec = _spec_with_assets({"repo": "https://example.com/repo.git"})
        assert _validator_from_spec(tmp_path, spec).validate() is False

    def test_grouped_parent_extra_metadata_fails(self, tmp_path):
        # Parent-level owner/mode would be silently dropped by flattening;
        # metadata belongs on each item.
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "ref": "main",
                    "mode": "0755",
                    "items": [{"source": "a", "destination": "/opt/a"}],
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False


class TestGroupedAssets:
    def test_grouped_syntax_still_validates(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "ref": "main",
                    "items": [
                        {"source": "a/", "destination": "/opt/a"},
                        {
                            "source": "b.sh",
                            "destination": "/usr/local/bin/b.sh",
                            "mode": "0755",
                        },
                    ],
                }
            ],
            spec_version=2.7,
        )
        assert _validator_from_spec(tmp_path, spec).validate() is True

    def test_unknown_asset_keyword_fails(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "source": "x",
                    "destination": "/opt/x",
                    "permissions": "0755",
                }
            ]
        )
        assert _validator_from_spec(tmp_path, spec).validate() is False


class TestAssetVersionGating:
    def test_27_features_on_older_declared_version_warn(self, tmp_path):
        spec = _spec_with_assets(
            [{"inline": "hi\n", "destination": "/opt/hi"}], spec_version=2.5
        )
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is True
        assert any(
            "spec_version" in w and "2.7" in w for w in validator.logger.warnings
        )

    def test_plain_repo_asset_on_old_version_no_warn(self, tmp_path):
        spec = _spec_with_assets(
            [
                {
                    "repo": "https://example.com/repo.git",
                    "source": "x",
                    "destination": "/opt/x",
                }
            ],
            spec_version=2.5,
        )
        validator = _validator_from_spec(tmp_path, spec)
        assert validator.validate() is True
        # The logger is a process-wide singleton; assert no asset-gate warning
        # was produced rather than emptiness of the shared list.
        assert not any(
            "Asset" in w and "spec_version" in w for w in validator.logger.warnings
        )
