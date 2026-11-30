"""Tests for spec-2.4 per-repository contribution ignores.

A repository entry may declare `ignore: [notebooks, code, data]` to suppress
any subset of its contributions while the remaining classes are still
collected. Absent or empty `ignore` must preserve the pre-2.4 behavior of
collecting everything.
"""

import yaml

from nb_wrangler.config import WranglerConfig, set_args_config


def _make_valid_spec_dict():
    """Minimal valid wrangler spec dict (in-memory)."""
    return {
        "image_spec_header": {
            "image_name": "test-image",
            "kernel_name": "test-kernel",
            "deployment_name": "wrangler",
            "python_version": "3.12",
            "valid_on": "2026-01-01",
            "expires_on": "2027-01-01",
        },
        "repositories": {},
        "extra_mamba_packages": [],
        "common_mamba_packages": [],
        "extra_pip_packages": [],
        "common_pip_packages": [],
        "apt_packages": [],
        "system": {
            "spec_version": 2.4,
            "spi": {"repo": "https://example.com/spi.git"},
            "nb-wrangler": {"repo": "https://example.com/nbw.git"},
            "date_updated": "2026-01-01T00:00:00",
        },
    }


def _make_repo_layout(tmp_path):
    """Fake two 'cloned' repos, each with one notebook and one requirements file."""
    for repo in ("repo_a", "repo_b"):
        nb_dir = tmp_path / "repos" / repo / "nb"
        nb_dir.mkdir(parents=True)
        (nb_dir / "nb.ipynb").write_text("{}")
        (nb_dir / "requirements.txt").write_text("numpy\n")


def _make_selections():
    return {
        "sel_a": {
            "repo": "repo_a",
            "root_directory": ".",
            "include_subdirs": ["repo_a/.*"],
        },
        "sel_b": {
            "repo": "repo_b",
            "root_directory": ".",
            "include_subdirs": ["repo_b/.*"],
        },
    }


def _load_sm(tmp_path, spec_dict, dev=False):
    from nb_wrangler.spec_manager import SpecManager

    set_args_config(
        WranglerConfig(
            workflows=[],
            spec_file="",
            repos_dir=tmp_path / "repos",
            output_dir=tmp_path / "out",
            dev=dev,
        )
    )
    spec_file = tmp_path / "spec.yaml"
    spec_file.write_text(yaml.dump(spec_dict, default_flow_style=False))
    sm = SpecManager()
    assert sm.load_spec(spec_file) is True
    assert sm.validate() is True
    return sm


class TestNotebookAndCodeIgnore:
    """Notebook/code collection respects per-repo `ignore`, class by class."""

    def _spec(self, repo_b_ignore=None):
        repos = {
            "repo_a": {"url": "https://example.com/repo_a.git"},
            "repo_b": {"url": "https://example.com/repo_b.git"},
        }
        if repo_b_ignore is not None:
            repos["repo_b"]["ignore"] = list(repo_b_ignore)
        spec = _make_valid_spec_dict()
        spec["repositories"] = repos
        spec["selected_notebooks"] = _make_selections()
        return spec

    def test_absent_ignore_collects_everything(self, tmp_path):
        """Regression: no `ignore` anywhere keeps the pre-2.4 collect-everything behavior."""
        _make_repo_layout(tmp_path)
        sm = _load_sm(tmp_path, self._spec())
        notebooks = sm.flatten_req_data(sm.collect_notebook_paths())
        reqs = sm.flatten_req_data(sm.get_requirements_files())
        assert any("repo_a/nb/nb.ipynb" in p for p in notebooks)
        assert any("repo_b/nb/nb.ipynb" in p for p in notebooks)
        assert any("repo_a/nb/requirements.txt" in p for p in reqs)
        assert any("repo_b/nb/requirements.txt" in p for p in reqs)

    def test_ignore_notebooks_filters_only_notebooks(self, tmp_path):
        """`ignore: [notebooks]` must not touch the repo's code contribution."""
        _make_repo_layout(tmp_path)
        sm = _load_sm(tmp_path, self._spec(repo_b_ignore=["notebooks"]))
        notebooks = sm.flatten_req_data(sm.collect_notebook_paths())
        reqs = sm.flatten_req_data(sm.get_requirements_files())
        assert not any("repo_b" in p for p in notebooks)
        assert any("repo_a/nb/nb.ipynb" in p for p in notebooks)
        # Code from repo_b is NOT ignored and must still be collected.
        assert any("repo_b/nb/requirements.txt" in p for p in reqs)
        assert any("repo_a/nb/requirements.txt" in p for p in reqs)

    def test_ignore_code_filters_only_requirements(self, tmp_path):
        """`ignore: [code]` must not touch the repo's notebook contribution."""
        _make_repo_layout(tmp_path)
        sm = _load_sm(tmp_path, self._spec(repo_b_ignore=["code"]))
        notebooks = sm.flatten_req_data(sm.collect_notebook_paths())
        reqs = sm.flatten_req_data(sm.get_requirements_files())
        assert any("repo_b/nb/nb.ipynb" in p for p in notebooks)
        assert not any("repo_b" in p for p in reqs)
        assert any("repo_a/nb/requirements.txt" in p for p in reqs)

    def test_ignore_all_classes_filters_everything(self, tmp_path):
        """Ignoring both classes yields nothing from that repo at all."""
        _make_repo_layout(tmp_path)
        sm = _load_sm(tmp_path, self._spec(repo_b_ignore=["notebooks", "code"]))
        notebooks = sm.flatten_req_data(sm.collect_notebook_paths())
        reqs = sm.flatten_req_data(sm.get_requirements_files())
        assert all("repo_b" not in p for p in notebooks)
        assert all("repo_b" not in p for p in reqs)

    def test_empty_ignore_list_collects_everything(self, tmp_path):
        """An explicit empty `ignore` list must behave like an absent one."""
        _make_repo_layout(tmp_path)
        sm = _load_sm(tmp_path, self._spec(repo_b_ignore=[]))
        notebooks = sm.flatten_req_data(sm.collect_notebook_paths())
        assert any("repo_b/nb/nb.ipynb" in p for p in notebooks)

    def test_dev_override_ignore_active_only_in_dev_mode(self, tmp_path):
        """dev_overrides.repositories.<name>.ignore applies with --dev only."""
        _make_repo_layout(tmp_path)
        spec = self._spec()
        spec["dev_overrides"] = {"repositories": {"repo_b": {"ignore": ["notebooks"]}}}

        # prod mode: the override is ignored, everything is collected.
        sm_prod = _load_sm(tmp_path, spec, dev=False)
        notebooks_prod = sm_prod.flatten_req_data(sm_prod.collect_notebook_paths())
        assert any("repo_b/nb/nb.ipynb" in p for p in notebooks_prod)

        # dev mode: the override applies and repo_b notebooks vanish.
        sm_dev = _load_sm(tmp_path, spec, dev=True)
        notebooks_dev = sm_dev.flatten_req_data(sm_dev.collect_notebook_paths())
        assert all("repo_b" not in p for p in notebooks_dev)
        assert any("repo_a/nb/nb.ipynb" in p for p in notebooks_dev)


class TestDataContributionIgnore:
    """`ignore: [data]` suppresses a repo's refdata_dependencies collection."""

    def _make_dw(self, tmp_path):
        from nb_wrangler.data_wrangler import DataWrangler
        from nb_wrangler.repository import RepositoryManager
        from nb_wrangler.pantry import NbwPantry
        from nb_wrangler.environment import EnvironmentManager

        set_args_config(
            WranglerConfig(workflows=[], spec_file="", repos_dir=tmp_path / "repos")
        )
        sm = _load_sm(tmp_path, _make_valid_spec_dict())
        pantry = NbwPantry()
        repo_manager = RepositoryManager(tmp_path / "repos")
        env_manager = EnvironmentManager()
        return DataWrangler(sm, pantry, repo_manager, env_manager)

    def test_data_ignored_repo_excluded_from_urls(self, tmp_path):
        dw = self._make_dw(tmp_path)
        output_repos = {
            "repo_a": {"url": "https://example.com/repo_a.git"},
            "repo_b": {
                "url": "https://example.com/repo_b.git",
                "ignore": ["data"],
            },
        }
        urls = dw._collect_repo_urls(output_repos)
        assert urls == ["https://example.com/repo_a.git"]

    def test_no_ignore_returns_all_urls(self, tmp_path):
        dw = self._make_dw(tmp_path)
        output_repos = {
            "repo_a": {"url": "https://example.com/repo_a.git"},
            "repo_b": {"url": "https://example.com/repo_b.git"},
        }
        urls = dw._collect_repo_urls(output_repos)
        assert urls == [
            "https://example.com/repo_a.git",
            "https://example.com/repo_b.git",
        ]

    def test_data_filtering_independent_of_other_classes(self, tmp_path):
        """Ignoring notebooks/code must NOT suppress the data contribution."""
        dw = self._make_dw(tmp_path)
        output_repos = {
            "repo_b": {
                "url": "https://example.com/repo_b.git",
                "ignore": ["notebooks", "code"],
            }
        }
        urls = dw._collect_repo_urls(output_repos)
        assert urls == ["https://example.com/repo_b.git"]
