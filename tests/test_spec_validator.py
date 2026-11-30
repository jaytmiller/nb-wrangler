"""Tests for nb_wrangler/spec_validator.py."""

from unittest.mock import MagicMock

from nb_wrangler.config import WranglerConfig, set_args_config


def _make_validator(tmp_path):
    """Create a SpecValidator with a mock SpecManager that exposes required attributes."""
    from nb_wrangler.spec_manager import SpecManager
    from nb_wrangler.spec_validator import SpecValidator

    set_args_config(
        WranglerConfig(workflows=[], spec_file="", repos_dir=tmp_path / "repos")
    )

    # Build a minimal valid spec fixture
    valid_spec = {
        "image_spec_header": {
            "image_name": "test",
            "kernel_name": "test-env",
            "deployment_name": "wrangler",
            "python_version": "3.12",
        },
        "repositories": {},
        "extra_mamba_packages": [],
        "common_mamba_packages": [],
        "extra_pip_packages": [],
        "common_pip_packages": [],
        "apt_packages": [],
        "system": {
            "spec_version": 2.3,
            "spi": {"repo": "https://example.com/spi.git"},
            "nb-wrangler": {"repo": "https://example.com/nbw.git"},
            "date_updated": "2026-01-01T00:00:00",
        },
    }

    mock_sm = MagicMock()
    mock_sm._spec = valid_spec
    mock_sm.header = valid_spec["image_spec_header"]
    mock_sm.inline_mamba_spec = None
    mock_sm.environment_spec = None
    mock_sm.repositories = {}
    mock_sm.notebook_selections = {}
    mock_sm.system = valid_spec["system"]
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
    mock_sm.inline_mamba_spec is None
    mock_sm.config.dev = False

    validator = SpecValidator(mock_sm)
    return validator, mock_sm


def _make_bad_validator(tmp_path, invalid_spec, sm_kwargs=None):
    """Create a validator that reports errors."""
    from nb_wrangler.spec_manager import SpecManager
    from nb_wrangler.spec_validator import SpecValidator

    set_args_config(WranglerConfig(workflows=[], repos_dir=tmp_path / "repos"))

    mock_sm = MagicMock()
    mock_sm._spec = invalid_spec
    mock_sm.header = invalid_spec.get("image_spec_header", {})
    mock_sm.inline_mamba_spec = None
    mock_sm.environment_spec = None
    mock_sm.repositories = {}
    mock_sm.notebook_selections = invalid_spec.get("selected_notebooks", {})
    mock_sm.system = invalid_spec.get("system", {})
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

    if sm_kwargs:
        for k, v in sm_kwargs.items():
            setattr(mock_sm, k, v)

    validator = SpecValidator(mock_sm)
    return validator, mock_sm


class TestValidate:
    def test_valid_spec_returns_true(self, tmp_path):
        validator, _ = _make_validator(tmp_path)
        assert validator.validate() is True

    def test_empty_spec_returns_false(self, tmp_path):
        from nb_wrangler.spec_validator import SpecValidator

        mocker = MagicMock()
        mocker._spec = None
        log = MagicMock(error=MagicMock(return_value=False))
        mocker.logger = log
        v = SpecValidator(mocker)
        assert v.validate() is False


class TestMissingRequiredField:
    def test_missing_image_name_logged_error(self, tmp_path):
        spec = {
            "image_spec_header": {},
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
            },
        }
        validator, mock_sm = _make_bad_validator(tmp_path, spec)

        assert validator.validate() is False


class TestUnknownTopLevelKeyword:
    def test_unknown_top_level_with_no_inline_mamba(self, tmp_path):
        spec = {
            "image_spec_header": {
                "image_name": "test",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "extra_mamba_packages": [],
            "common_mamba_packages": [],
            "extra_pip_packages": [],
            "common_pip_packages": [],
            "apt_packages": [],
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "unknown_field": True,
        }
        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False


class TestEnvironmentSpecValidation:
    def test_zero_methods_defined_error(self, tmp_path):
        spec = {
            "image_spec_header": {},
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
            },
        }
        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False

    def test_multiple_methods_defined_error(self, tmp_path):
        """Test that having both inline_mamba_spec and environment_spec triggers a validation error."""
        spec = {
            "image_spec_header": {"python_version": "3.12"},
            "repositories": {},
            "extra_mamba_packages": [{"name": "pkg"}],
            "common_mamba_packages": [],
            "extra_pip_packages": [],
            "common_pip_packages": [],
            "apt_packages": [],
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
        }

        class MockInline:
            pass

        from nb_wrangler.spec_validator import SpecValidator

        mocker = MagicMock()
        mocker._spec = spec
        mocker.header = spec["image_spec_header"]
        mocker.inline_mamba_spec = MockInline()
        mocker.environment_spec = {"channels": []}  # also defined
        mocker.repositories = {}
        mocker.notebook_selections = {}
        mocker.system = spec["system"]
        mocker.REQUIRED_KEYWORDS = {
            "image_spec_header": [],
            "repositories": [],
            "system": {},
        }
        mocker.ALLOWED_KEYWORDS = {}
        mocker.config.dev = False

        v = SpecValidator(mocker)
        result = v.validate()
        assert result is False


class TestSimpleDefinitionValidation:
    def test_missing_kernel_name(self, tmp_path):
        spec = {
            "image_spec_header": {"python_version": "3.12"},
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
            },
        }
        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False


class TestExternalSpecValidation:
    def test_missing_uri_and_repo(self, tmp_path):
        from nb_wrangler.spec_validator import SpecValidator

        spec = {
            "image_spec_header": {},
            "repositories": {"myrepo": {"url": "https://example.com/repo.git"}},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
            },
        }

        mocker = MagicMock()
        mocker._spec = spec
        mocker.header = {}
        mocker.inline_mamba_spec = None
        mocker.environment_spec = {}
        mocker.repositories = spec["repositories"]

        v = SpecValidator(mocker)
        result = v.validate()
        assert result is False

    def test_uri_cannot_mix_with_repo(self, tmp_path):
        from nb_wrangler.spec_validator import SpecValidator

        spec = {
            "image_spec_header": {},
            "repositories": {"myrepo": {"url": "https://example.com/r.git"}},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
            },
        }

        mocker = MagicMock()
        mocker._spec = spec
        mocker.header = {}
        mocker.inline_mamba_spec = None
        mocker.environment_spec = {
            "uri": "http://example.com/env.yaml",
            "repo": "myrepo",
        }
        mocker.repositories = spec["repositories"]
        mocker.allowed_keywords = {}
        mocker.logger = MagicMock(error=MagicMock(return_value=False))
        mocker.config.dev = False

        v = SpecValidator(mocker)
        assert v.validate() is False


class TestNotebookSelectionsValidation:
    def test_missing_repo_in_selection(self, tmp_path):
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "selected_notebooks": {
                "nb1": {"root_directory": ".", "include_subdirs": ["."]}
            },
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
        }

        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False


class TestSystemValidation:
    def test_missing_spec_version(self, tmp_path):
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {"spi": {"repo": "r"}, "nb-wrangler": {"repo": "r"}},
        }

        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False

    def test_invalid_spec_version(self, tmp_path):
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": "not-a-number",
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
            },
        }

        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False

    def test_newer_spec_version_warns(self, tmp_path):
        # A spec version greater than WRANGLER_SPEC_VERSION should produce a warning.
        from nb_wrangler.constants import WRANGLER_SPEC_VERSION

        newer = int(WRANGLER_SPEC_VERSION) + 1
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": newer,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
        }

        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is True
        # The warning should be captured in the logger's warnings list.
        warn_msgs = [str(w) for w in validator.logger.warnings]
        assert any("newer than supported" in m for m in warn_msgs)


class TestSpiSectionValidation:
    def test_missing_spi_section(self, tmp_path):
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
        }

        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False


class TestDevOverridesValidation:
    """Tests for the dev_overrides / deactivated_dev_overrides allow-list validation."""

    def test_clean_dev_overrides_section_is_valid(self, tmp_path):
        # Regression for the happy dev path: known keys only -> validate True.
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "dev_overrides": {
                "repositories": {"rom": {"url": "u", "ref": "dev"}},
                "system": {"spi": {"ref": "dev"}, "primary_repo": "rom"},
                # Legit list-package override (per Task 1 extended schema)
                "common_pip_packages": ["git+https://example.com/nbw.git@dev"],
            },
        }
        validator, _ = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is True

    def test_unknown_override_key_rejected(self, tmp_path):
        # The exact reported bug: "common_pip" typo must now fail loudly.
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "dev_overrides": {"common_pip": ["git+https://example.com/x@dev"]},  # typo!
        }
        validator, _ = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False

    def test_list_package_override_accepted_not_rejected(self, tmp_path):
        # Guards against over-tightening: a known extended list key must validate.
        for prop in (
            "extra_mamba_packages",
            "common_mamba_packages",
            "extra_pip_packages",
            "common_pip_packages",
            "apt_packages",
        ):
            spec = {
                "image_spec_header": {
                    "image_name": "t",
                    "kernel_name": "k",
                    "deployment_name": "w",
                    "python_version": "3.12",
                },
                "repositories": {},
                "system": {
                    "spec_version": 2.3,
                    "spi": {"repo": "r"},
                    "nb-wrangler": {"repo": "r"},
                    "date_updated": "x",
                },
                "dev_overrides": {prop: ["pkg"]},
            }
            validator, _ = _make_bad_validator(tmp_path, spec)
            assert validator.validate() is True, f"{prop} override should validate"

    def test_unknown_nested_override_key_rejected(self, tmp_path):
        # Recurse into system -> commands and reject unknown sub-key.
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "dev_overrides": {
                "system": {
                    "commands": {"mamba": None, "bogus_cmd": None}
                }  # bad sub-key
            },
        }
        validator, _ = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False

    def test_deactivated_dev_overrides_validated_identically(self, tmp_path):
        # The second override section must be checked just like dev_overrides.
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "deactivated_dev_overrides": {
                "common_pip": ["git+https://example.com/x@dev"]
            },
        }
        validator, _ = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is False

    def test_no_override_section_is_valid(self, tmp_path):
        # Absence of both override sections must remain valid (no false positives).
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
        }
        validator, _ = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is True


class TestRepositoryIgnoreValidation:
    """Tests for the optional per-repository `ignore` contribution list
    (spec 2.4): must be a list of known contribution classes."""

    def _spec(self, repo_entry, dev_overrides=None):
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {"r1": repo_entry},
            "system": {
                "spec_version": 2.4,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
        }
        if dev_overrides is not None:
            spec["dev_overrides"] = dev_overrides
        return spec

    def test_valid_ignore_list_validates(self, tmp_path):
        spec = self._spec(
            {
                "url": "https://example.com/r.git",
                "ignore": ["notebooks", "code", "data"],
            }
        )
        validator, _ = _make_bad_validator(
            tmp_path, spec, sm_kwargs={"repositories": spec["repositories"]}
        )
        assert validator.validate() is True

    def test_ignore_not_a_list_rejected(self, tmp_path):
        spec = self._spec({"url": "https://example.com/r.git", "ignore": "code"})
        validator, _ = _make_bad_validator(
            tmp_path, spec, sm_kwargs={"repositories": spec["repositories"]}
        )
        assert validator.validate() is False

    def test_unknown_class_in_ignore_rejected(self, tmp_path):
        spec = self._spec(
            {"url": "https://example.com/r.git", "ignore": ["requirements"]}
        )
        validator, _ = _make_bad_validator(
            tmp_path, spec, sm_kwargs={"repositories": spec["repositories"]}
        )
        assert validator.validate() is False

    def test_ignore_in_dev_overrides_validates(self, tmp_path):
        # A dev_overrides block overriding `ignore` must pass allow-listing.
        spec = self._spec(
            {"url": "https://example.com/r.git"},
            dev_overrides={"repositories": {"r1": {"ignore": ["data"]}}},
        )
        validator, _ = _make_bad_validator(
            tmp_path, spec, sm_kwargs={"repositories": spec["repositories"]}
        )
        assert validator.validate() is True


class TestRefdataRemoteDataValidation:
    """Tests that the remote_data field in refdata_dependencies is accepted
    by spec validation (ignored, not processed)."""

    def test_remote_data_in_refdata_is_valid(self, tmp_path):
        """Spec with remote_data under refdata_dependencies should validate."""
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "refdata_dependencies": {
                "install_files": {
                    "demo": {
                        "version": "1.0.0",
                        "environment_variable": "DEMO_VAR",
                        "install_path": "${HOME}/data/",
                        "data_path": "demo_v1",
                        "data_url": ["https://example.com/data.tar.gz"],
                    }
                },
                "other_variables": {"EXTRA_VAR": "value"},
                "remote_data": {"some_key": "some_value"},
            },
        }
        validator, _ = _make_bad_validator(tmp_path, spec)
        assert validator.validate() is True

    def test_remote_data_in_dev_overrides_is_valid(self, tmp_path):
        """Spec with remote_data under dev_overrides.refdata_dependencies should validate."""
        spec = {
            "image_spec_header": {
                "image_name": "t",
                "kernel_name": "k",
                "deployment_name": "w",
                "python_version": "3.12",
            },
            "repositories": {},
            "system": {
                "spec_version": 2.3,
                "spi": {"repo": "r"},
                "nb-wrangler": {"repo": "r"},
                "date_updated": "x",
            },
            "refdata_dependencies": {
                "install_files": {
                    "demo": {
                        "version": "1.0.0",
                        "environment_variable": "DEMO_VAR",
                        "install_path": "${HOME}/data/",
                        "data_path": "demo_v1",
                        "data_url": ["https://example.com/data.tar.gz"],
                    }
                },
                "other_variables": {"EXTRA_VAR": "value"},
                "remote_data": {"base_key": "base_value"},
            },
            "dev_overrides": {
                "refdata_dependencies": {
                    "other_variables": {"EXTRA_VAR": "dev_value"},
                    "remote_data": {"dev_key": "dev_value"},
                }
            },
        }
        validator, mock_sm = _make_bad_validator(tmp_path, spec)
        mock_sm.config.dev = True
        assert validator.validate() is True
