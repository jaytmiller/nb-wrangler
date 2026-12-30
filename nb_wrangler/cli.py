# nb_wrangler/cli.py
"""Command line interface for nb-wrangler."""

import os
import sys
import argparse
import cProfile
import pstats

from . import wrangler
from . import utils
from . import logger
from . import config as config_mod
from . import constants
from .constants import (
    VALID_LOG_TIME_MODES,
    DEFAULT_LOG_TIMES_MODE,
    VALID_COLOR_MODES,
    DEFAULT_COLOR_MODE,
    REPOS_DIR,
    DEFAULT_DATA_ENV_VARS_MODE,
    NOTEBOOK_TEST_MAX_SECS,
    NOTEBOOK_TEST_JOBS,
    NOTEBOOK_TEST_EXCLUDE,
    VALID_ARCHIVE_FORMATS,
    NBW_OVERRIDES_MODE,
)


def parse_args():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Process notebook image specification YAML and prepare notebook environment, data, and tests."
    )
    parser.add_argument(
        "spec_uri",
        nargs="?",
        default=None,
        type=str,
        help="URI to the YAML specification file:  simple path, file:// path, https://, http://, or s3://",
    )

    workflows_group = parser.add_argument_group(
        "Workflows", "Multi-step high level work flows for nb-wrangler tasks."
    )
    workflow_flags = [
        (
            "--curate",
            "curation",
            "Execute the curation workflow for spec development to add compiled requirements and build environments.",
        ),
        (
            "--reinstall",
            "reinstall",
            "Install requirements defined by a pre-compiled spec.",
        ),
        (
            "--reset-curation",
            "reset_curation",
            "Reset the environment and spec to force re-evuation of all env inputs (env-delete, env-compact, spec-reset, delete-repos)",
        ),
        (
            "--data-curate",
            "data_curation",
            "Execute multi-step workflow to import data specs from notebook repos and collect metadata.",
        ),
        (
            "--data-reinstall",
            "data_reinstall",
            "Execute multi-step workflow to install and validate data, and define env vars, based on the wrangler spec.",
        ),
        (
            "--data-reset-curation",
            "data_reset_curation",
            "Delete the data downloads and spec data info so a follow-on data curation will reevaluate all data inputs.",
        ),
        (
            "--submit-for-build",
            "submit_for_build",
            "Submit fully elaborated requirements/spec for automatic image building.",
        ),
        (
            "--inject-spi",
            "inject_spi",
            "Inject curation products into the Science Platform Images repo clone at the specified existing 'deployment' to jump start 'classic builds'.",
        ),
    ]
    for flag, workflow_const, help in workflow_flags:
        workflows_group.add_argument(
            flag,
            dest=workflow_const,
            action="store_true",
            help=help,
        )
    # See below for setup of args.workflows after parsing

    spi_group = parser.add_argument_group(
        "SPI Automation",
        "Flags to automate Docker builds and git operations for --inject-spi.",
    )
    spi_group.add_argument(
        "--spi-branch",
        type=str,
        default="",
        # help=argparse.SUPPRESS,  # "Create a new branch in the SPI repo with this name."
    )
    spi_group.add_argument(
        "--spi-commit-message",
        nargs="+",
        type=str,
        default="",
        # help=argparse.SUPPRESS,  # "Commit message for the new branch. If not provided, a default message will be used."
    )
    spi_group.add_argument(
        "--spi-prune-docker",
        action="store_true",
        help="Prune old Docker images before a build.",
    )
    spi_group.add_argument(
        "--spi-inject-reqs",
        action="store_true",
        help="Copy the apppropriate requirements fields from the wrangler spec into locations in the SPI repo clone.",
    )
    spi_group.add_argument(
        "--spi-image-build",
        action="store_true",
        help="Trigger a Docker build in the SPI repo.",
    )
    spi_group.add_argument(
        "--spi-push-branch",
        action="store_true",
        help="Push the new branch to the remote SPI repo.",
    )
    spi_group.add_argument(
        "--spi-pr",
        action="store_true",
        help="Create a pull request for the new branch in the SPI repo.",
    )
    spi_group.add_argument(
        "--spi-image-name",
        action="store_true",
        help="Print the image name corresponding to the current spec to stdout and exit.",
    )
    spi_group.add_argument(
        "--spi-run-lab",
        action="store_true",
        default=False,
        dest="spi_run_lab",
        help=(
            "Run jupyter lab in a Docker container for the SPI deployment based on the current spec.\n"
            "Choose 'Shutdown Jupyter Lab' from the lab File menu to exit cleanly when you're done."
        ),
    )
    spi_group.add_argument(
        "--spi-image-test",
        nargs="?",
        type=str,
        default=None,
        const="",
        dest="spi_image_test",
        metavar="PARAMS",
        help=(
            "Run the image-test script for the SPI deployment. PARAMS is a single string of parameters passed to\n"
            "the nested image-test invocation; it is split on whitespace into individual arguments (quote each\n"
            "parameter and any attached value, e.g. '\"--test-notebooks --dev --verbose\"'). If present without\n"
            "a value an empty parameter list is used.  You must specify: no parameters (--test-imports) or one of"
            "--test-imports, --test-notebooks, --test-all as your first parameter in the string.  You must use\n"
            "the form --spi-image-test='parameters...' for it to parse correctly with parameters."
        ),
    )
    spi_group.add_argument(
        "--spi-image-scan",
        action="store_true",
        default=False,
        dest="spi_image_scan",
        help=(
            "Run the image-scan script for the SPI deployment based on the current spec.\n"
            "Scans the built Docker image for security vulnerabilities."
        ),
    )

    registry_group = parser.add_argument_group(
        "Registry / Docker",
        "Flags to interact with Docker registries and images.",
    )
    registry_group.add_argument(
        "--docker-pull",
        type=str,
        metavar="IMAGE",
        help="Pull a Docker image from a registry.",
    )
    registry_group.add_argument(
        "--docker-cat",
        type=str,
        metavar="IMAGE",
        help="Extract and print /spec.yaml from a Docker image to stdout.",
    )
    registry_group.add_argument(
        "--docker-list",
        type=str,
        metavar="SPEC_GLOB",
        help="List all spec names matching the spec-glob from the registry.",
    )

    dev_group = parser.add_argument_group(
        "Development Overrides",
        "Flags for managing development-specific overrides in the spec.",
    )
    dev_mode_group = dev_group.add_mutually_exclusive_group()
    dev_mode_group.add_argument(
        "--dev",
        action="store_true",
        default=NBW_OVERRIDES_MODE
        == "--dev",  # either set env var or default to auto-mode=False
        help="Enable development overrides defined in the spec. (Implicit for some workflows).",
    )
    dev_mode_group.add_argument(
        "--prod",
        action="store_true",
        default=NBW_OVERRIDES_MODE
        == "--prod",  # either set env var or default to auto-mode=False
        help="Force production mode, disabling any development overrides.",
    )
    env_group = parser.add_argument_group(
        "Environment",
        "Setup and management of spec'ed base environment managed by mamba.",
    )
    env_group.add_argument(
        "--env-init",
        action="store_true",
        dest="env_init",
        help="Create and kernelize the target environment before curation run. See also --env-delete.",
    )
    env_group.add_argument(
        "--env-delete",
        action="store_true",
        dest="env_delete",
        help="Completely delete the target environment after processing.",
    )
    env_group.add_argument(
        "--env-archive-delete",
        action="store_true",
        dest="env_archive_delete",
        help="Delete the 'code' portions of the pantry for the current spec (environment archives).",
    )
    env_group.add_argument(
        "--env-pack",
        action="store_true",
        dest="env_pack",
        help="Pack the target environment into an archive file and store in the pantry.",
    )
    env_group.add_argument(
        "--env-unpack",
        action="store_true",
        dest="env_unpack",
        help="Unpack a previously packed archive file into the live environment directory.",
    )
    env_group.add_argument(
        "--env-register",
        action="store_true",
        dest="env_register",
        help="Register the target environment with Jupyter as a kernel.",
    )
    env_group.add_argument(
        "--env-unregister",
        action="store_true",
        dest="env_unregister",
        help="Unregister the target environment from Jupyter.",
    )
    env_group.add_argument(
        "--env-kernel-cleanup",
        action="store_true",
        help="Scans the user's kernel registry for 'dead' kernels (kernels pointing to non-existent environments) and removes them.",
    )
    env_group.add_argument(
        "--env-lock",
        action="store_true",
        dest="env_lock",
        help="Lock the mamba layer. During curation, capture the created environment's "
        "resolved package URLs into the spec as an out.mamba_locks entry (one package "
        "per list element) tagged with this platform. During reinstall, convert that "
        "entry back to @EXPLICIT form and replay it verbatim for a matching platform "
        "(no re-solve). When NOT set, curation captures nothing and instead retires "
        "this platform's recorded entry so a stale lock can never override the loose "
        "spec; other platforms' entries are kept. Base and mission environments "
        "are locked independently.",
    )
    env_group.add_argument(
        "--env-compact",
        action="store_true",
        dest="env_compact",
        help="Compact the wrangler installation by deleting package caches, etc.",
    )
    env_group.add_argument(
        "--env-archive-format",
        default="",
        type=str,
        dest="env_archive_format",
        help="Override format for environment pack/unpack, nominally one of: "
        + str(VALID_ARCHIVE_FORMATS),
    )
    env_group.add_argument(
        "--env-print-name",
        action="store_true",
        help="Print the environment name associated with this spec to stdout.",
    )
    env_group.add_argument(
        "--env-activate",
        action="store_true",
        dest="env_activate",
        help="Print a shell snippet (for eval/source) that activates the spec's "
        "environment by absolute path, including any data exports.",
    )
    env_group.add_argument(
        "--env-deactivate",
        action="store_true",
        dest="env_deactivate",
        help="Print a shell snippet (for eval/source) that deactivates the current mamba environment.",
    )
    packages_group = parser.add_argument_group(
        "Packages", "Setup and management of spec'ed Python packages managed by pip."
    )
    packages_group.add_argument(
        "--packages-compile",
        action="store_true",
        dest="packages_compile",
        help="Compile spec and input package lists to generate pinned requirements and other metadata for target environment.",
    )
    packages_group.add_argument(
        "--packages-ignore-versions",
        action="store_true",
        dest="packages_ignore_versions",
        help="Remove version constraints from notebook requirements.txt files before environment compilation.",
    )
    packages_group.add_argument(
        "--packages-omit-spi",
        action="store_true",
        dest="packages_omit_spi",
        help="Don't include the 'common' packages used by all missions in all current SPI based mission environments, may affect GUI capabilty.",
    )
    packages_group.add_argument(
        "--packages-install",
        action="store_true",
        dest="packages_install",
        help="Install compiled base and pip requirements into target/test environment.",
    )
    packages_group.add_argument(
        "--packages-uninstall",
        action="store_true",
        dest="packages_uninstall",
        help="Remove the compiled packages from the target environment after processing.",
    )

    testing_group = parser.add_argument_group("Testing", "Wrangler test commands.")
    testing_group.add_argument(
        "-t",
        "--test-all",
        default=None,
        const=".*",
        nargs="?",
        type=str,
        help="Run both --test-imports and --test-notebooks.",
    )
    testing_group.add_argument(
        "--test-imports",
        default=None,
        const=".*",
        nargs="?",
        type=str,
        help="Attempt to import every package explicitly imported by one of the spec'd notebooks.",
    )
    testing_group.add_argument(
        "--test-notebooks",
        "--test-notebooks-include",
        default=None,
        const=".*",
        nargs="?",
        type=str,
        help="Test spec'ed notebooks matching patterns (comma-separated regexes) in target environment. Default regex: .*",
    )
    testing_group.add_argument(
        "--test-notebooks-exclude",
        default=NOTEBOOK_TEST_EXCLUDE,
        type=str,
        help="Exclude notebooks from notebook test, defaulting to none,  otherwise comma-separated-regex str,  e.g. pat1,pat2",
    )
    testing_group.add_argument(
        "--test-copy-shared",
        type=str,
        default="",
        help="Glob Python modules at <path> and copy them to the runtime directory where an individual import test is running with respect to a particular notebook.",
    )
    testing_group.add_argument(
        "--test-isolate-notebook",
        action="store_true",
        default=False,
        dest="test_isolate_notebook",
        help="Isolate notebook tests by copying the notebook directory into a temporary directory. When disabled (default), tests run in-place using the notebook's parent directory.",
    )
    testing_group.add_argument(
        "--jobs",
        default=NOTEBOOK_TEST_JOBS,
        type=int,
        help="Number of parallel jobs for notebook testing.",
    )
    testing_group.add_argument(
        "--timeout",
        default=NOTEBOOK_TEST_MAX_SECS,
        type=int,
        help="Timeout in seconds for notebook tests.",
    )

    data_group = parser.add_argument_group(
        "Data", "Setup and management of spec'ed application data."
    )
    data_group.add_argument(
        "--data-collect",
        action="store_true",
        help="Collect data archive and installation info and add to spec.",
    )
    data_group.add_argument(
        "--data-list",
        action="store_true",
        help="List out data archives which can be downloaded, stored, installed, etc.  Helps identify selection strings to operate on subsets of data.",
    )
    data_group.add_argument(
        "--data-download",
        action="store_true",
        help="Download data archive files to the pantry.",
    )
    data_group.add_argument(
        "--data-update",
        action="store_true",
        help="""Update metadata for data archives, e.g. length and hash.""",
    )
    data_group.add_argument(
        "--data-validate",
        action="store_true",
        help="""Validate the archive files stored in pantry against metadata from the wrangler spec.""",
    )
    data_group.add_argument(
        "--data-unpack",
        action="store_true",
        help="""Unpack the data archive files stored in pantry to the directory spec'd in --data-dir.""",
    )
    data_group.add_argument(
        "--data-pack",
        action="store_true",
        help="""Pack the live data directories in the pantry into their corresponding archive files, must be in spec.""",
    )
    data_group.add_argument(
        "--data-reset-spec",
        action="store_true",
        help="""Clear the 'data' sub-section of the 'out' section of the active nb-wrangler spec.""",
    )
    data_group.add_argument(
        "--data-delete",
        type=str,
        default="",
        choices=["archived", "unpacked", "both", ""],
        help="Delete data archive and/or unpacked files.",
    )
    data_group.add_argument(
        "--data-env-vars-mode",
        choices=["pantry", "spec"],
        default=DEFAULT_DATA_ENV_VARS_MODE,
        type=str,
        help="Define whether to locate unpacked data within the pantry or at locations from the refdata specs.",
    )
    data_group.add_argument(
        "--data-print-exports",
        action="store_true",
        help="Print sh/bash/zsh exports for data environment variables so they can be sourced or stored.",
    )
    data_group.add_argument(
        "--data-env-vars-no-auto-add",
        action="store_true",
        help="Do not automatically add data environment variables to nb-wrangler runtime os.environ.",
    )
    data_group.add_argument(
        "--data-select",
        default=".*",
        metavar="REGEXP",
        help="Regular expression to select specific data archives to operate on.",
    )
    data_group.add_argument(
        "--data-no-validation",
        action="store_true",
        help="""Skip data validatation metadata collection and verification.""",
    )
    data_group.add_argument(
        "--data-no-unpack-existing",
        action="store_true",
        help="""Skip data archive unpack if the target directory already exists indicating already unpacked.""",
    )
    data_group.add_argument(
        "--data-no-symlinks",
        action="store_true",
        default=True,
        help="""Do not create symlinks from install_data locations to the pantry data directory for the current spec during --data-unpack.""",
    )
    data_group.add_argument(
        "--data-symlinks",
        action="store_true",
        help="""Create symlinks from install_data locations to the pantry data directory for the current spec (standalone action, data not required).""",
    )
    data_group.add_argument(
        "--data-clean-symlinks",
        action="store_true",
        help="""Remove stale symlinks at install_data locations that no longer point to a valid target. Does not create new symlinks or remove directories/files.""",
    )
    notebook_group = parser.add_argument_group(
        "Notebook Clones",
        "Setup and management of local clones of spec'ed notebook repos.",
    )
    notebook_group.add_argument(
        "--clone-repos",
        action="store_true",
        help="Clone notebook repos to the directory indicated by --repos-dir.",
    )
    notebook_group.add_argument(
        "--repos-dir",
        type=str,
        default=REPOS_DIR,
        help="Directory where notebook and other repos will be cloned.",
    )
    notebook_group.add_argument(
        "--delete-repos",
        action="store_true",
        help="Delete --repo-dir and clones after processing.",
    )
    notebook_group.add_argument(
        "--repos-clean",
        type=str,
        nargs="?",
        default=None,
        const="__pycache__",
        help="Clean up specified patterns in cloned repos. Defaults to __pycache__.",
    )

    repo_update_group = notebook_group.add_mutually_exclusive_group()
    repo_update_group.add_argument(
        "--overwrite-local-changes",
        action="store_true",
        dest="overwrite_local_changes",
        help="In any cloned repo, overwrite any local, uncommitted changes to match the requested ref.",
    )
    repo_update_group.add_argument(
        "--stash-local-changes",
        action="store_true",
        dest="stash_local_changes",
        help="In any cloned repo, stash any local, uncommitted changes before matching the requested ref.",
    )
    repo_update_group.add_argument(
        "--use-dirty-repos",
        action="store_true",
        dest="use_dirty_repos",
        help="In any cloned repo, use the current state as-is, even if it has local changes or is on a different ref.",
    )

    spec_group = parser.add_argument_group(
        "Spec (nb-wrangler)", "Setup and management of wrangler spec itself."
    )
    spec_group.add_argument(
        "--spec-reset",
        action="store_true",
        dest="spec_reset",
        help="Reset spec to its original state by deleting output fields.  out.data section is preserved.",
    )
    spec_group.add_argument(
        "--spec-name",
        action="store_true",
        dest="spec_name",
        help="Generate a name suitable for referring to this image/spec/build and print to stdout.",
    )
    spec_group.add_argument(
        "--print-wrangler-repo",
        action="store_true",
        help="Print the nb-wrangler repository URL associated with this spec.",
    )
    spec_group.add_argument(
        "--print-wrangler-ref",
        action="store_true",
        help="Print the nb-wrangler repository ref associated with this spec.",
    )
    spec_group.add_argument(
        "--print-repo-tags",
        action="store_true",
        help="Print out the repositories sections of the spec with one URL and reference per line.",
    )
    spec_group.add_argument(
        "--spec-add",
        action="store_true",
        help="""Add the active spec to the pantry.  This creates a 'shelf' for one complete environment.""",
    )
    spec_group.add_argument(
        "--spec-init",
        type=str,
        metavar="FILENAME",
        help="""Generate a basic default nb-wrangler spec.yaml file template.""",
    )
    spec_group.add_argument(
        "--spec-list",
        action="store_true",
        help="""List all the available specs in the pantry.""",
    )
    spec_group.add_argument(
        "--spec-select",
        type=str,
        metavar="SPEC_REGEX",
        help="Select a stored spec by regex to use as the context for this wrangler run.",
    )
    spec_group.add_argument(
        "--spec-validate",
        action="store_true",
        dest="spec_validate",
        help="Validate the specification file without performing any curation actions.",
    )
    spec_group.add_argument(
        "--spec-update-hash",
        action="store_true",
        dest="spec_update_hash",
        help="Update spec SHA256 hash even if validation fails and continue processing.",
    )
    spec_group.add_argument(
        "--spec-ignore-hash",
        action="store_true",
        dest="spec_ignore_hash",
        help="Spec SHA256 hashes will not be added or verified upon re-installation.  Modifier to --validate and validation in general.",
    )
    spec_group.add_argument(
        "--spec-legacy-sha256",
        action="store_true",
        dest="spec_legacy_hash",
        help="Stamp spec_sha256 with the pre-canonical (0.9.x) hash algorithm so "
        "specs remain validatable by nb-wrangler releases that predate the "
        "canonical digest.  Validation always accepts both digests; this selects "
        "which one future stamps produce.",
    )
    spec_group.add_argument(
        "--spec-readonly",
        action="store_true",
        dest="spec_readonly",
        help="Treat the source spec as read-only: no step writes to it.  Any save "
        "that would change it (content change or hash repair) is refused "
        "(error + abort).  Unchanged saves are byte-for-byte no-ops.",
    )
    dev_group.add_argument(
        "--spec-disable-dev-overrides",
        action="store_true",
        help="Deactivate the 'dev_overrides' section from the spec file. Forces --prod mode.",
    )

    misc_group = parser.add_argument_group("Miscellaneous", "Global wrangler settings.")
    misc_group.add_argument(
        "--mamba-cmd",
        type=str,
        default=None,
        help="Override the mamba/micromamba executable command regardless of other explicit env var or spec settings.",
    )
    misc_group.add_argument(
        "--pip-cmd",
        type=str,
        default=None,
        dest="pip_command",
        help="Override the pip executable command regardless of other explicit env var or spec settings.",
    )
    misc_group.add_argument(
        "--favor-commands",
        type=str,
        default=None,
        dest="favor_commands",
        choices=["environment", "spec"],
        help="Discriminate between env vars and spec sttings when both are defined for MAMBA_CMD/PIP_CMD. --mamba-cmd and --pip-cmd override all other settings.",
    )
    misc_group.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG log output",
    )
    misc_group.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress all log output to stderr; only stdout will be visible.",
    )
    misc_group.add_argument(
        "--quiet-downloads",
        action="store_true",
        default=False,
        dest="quiet_downloads",
        help="Reduce download progress output: downloader output is captured and shown only if a download fails, "
        "where it is printed to stderr along with the error so CI pipelines remain debuggable after failures.",
    )
    misc_group.add_argument(
        "--debug",
        action="store_true",
        help="Drop into debugging with pdb on exceptions.",
    )
    misc_group.add_argument(
        "--profile",
        action="store_true",
        help="Run with cProfile and output profiling results to console.",
    )
    misc_group.add_argument(
        "--reset-log", action="store_true", help="Delete nb-wrangler.log file."
    )
    misc_group.add_argument(
        "--log-times",
        type=str,
        choices=VALID_LOG_TIME_MODES,
        default=DEFAULT_LOG_TIMES_MODE,
        help="Include timestamps in log messages, either as absolute/normal or elapsed times, both, or none.",
    )
    misc_group.add_argument(
        "--color",
        choices=VALID_COLOR_MODES,
        default=DEFAULT_COLOR_MODE,
        help="Colorize the log.",
    )
    misc_group.add_argument(
        "--version",
        action="store_true",
        help="Print the version of nb-wrangler to stdout and stop.",
    )

    parsed = parser.parse_args()

    workflows = [
        workflow[1] for workflow in workflow_flags if getattr(parsed, workflow[1], None)
    ]
    setattr(parsed, "workflows", workflows)

    return parsed


def _activate_by_name(name: str) -> bool:
    """Emit the shared shell-activation snippet treating `name` as an
    existing mamba environment name (rather than a spec), when that makes sense.

    Returns True if a snippet was emitted (the caller should exit 0); returns
    False so the spec-based path can proceed when `name` is an existing file,
    an explicit URI, or does not match a live environment (in which case the
    normal spec loading reports the problem).

    Mirrors the `--env-deactivate` fast path above: uses environment
    constants only, so it needs no global config setup.
    """
    from pathlib import Path

    if "://" in name or Path(name).exists():
        return False
    from . import activation
    from . import constants
    from .spec_manager import is_base_env_name

    mm_dir = Path(os.environ.get("NBW_MM") or constants.NBW_MM)
    env_path = mm_dir if is_base_env_name(name) else mm_dir / "envs" / name
    if not env_path.is_dir():
        return False
    snippet = activation.emit_activation(
        str(mm_dir),
        constants.NBW_MAMBA_CMD,
        activation.detect_shell(),
        str(env_path),
        name=name,
    )
    sys.stdout.write(snippet)
    return True


def main() -> int:
    """Main entry point for the CLI."""
    args = parse_args()
    if args.version:
        print(constants.__version__)
        return 0
    if args.env_deactivate:
        from . import activation

        from .constants import NBW_MAMBA_CMD

        sys.stdout.write(
            activation.emit_deactivate(NBW_MAMBA_CMD, activation.detect_shell())
        )
        return 0
    if (
        args.env_activate
        and args.spec_uri is not None
        and _activate_by_name(args.spec_uri)
    ):
        return 0
    if args.spec_init or args.docker_cat or args.docker_list:
        return _main(args)
    log = logger.WranglerLogger(quiet=args.quiet)
    log.info("Wrangler version:", constants.__version__)
    if args.spec_uri is None:
        if os.environ.get("NBW_SPEC") is None:
            if not args.docker_pull:
                log.error("No wrangler spec given and NBW_SPEC is not set, quitting...")
                return 1
        else:
            spec = os.environ["NBW_SPEC"]
            log.info(f"Using spec defined by NBW_SPEC = {spec}")
            args.spec_uri = spec
    if args.profile:
        with cProfile.Profile() as pr:
            success = _main(args)
            pstats.Stats(pr).sort_stats("cumulative").print_stats(50)
    else:
        success = _main(args)

    return success


def _main(args) -> int:
    """Main entry point for the CLI."""
    if args.spec_init:
        if utils.generate_spec_template(args.spec_init):
            print(f"Generated spec template: {args.spec_init}")
            return 0
        else:
            return 1

    config = config_mod.WranglerConfig.from_args(args)
    config_mod.set_args_config(config)
    log = logger.get_configured_logger()

    if args.docker_list and not args.spec_uri:
        from .registry import RegistryManager

        tags = RegistryManager().list_specs(args.docker_list)
        for tag in tags:
            print(tag)
        return 0

    if args.docker_cat:
        from .registry import RegistryManager

        content = RegistryManager().cat_spec(args.docker_cat)
        if content:
            sys.stdout.write(content)
            return 0
        return 1

    if args.docker_pull and not args.spec_uri:
        from .registry import RegistryManager

        return 0 if RegistryManager().pull(args.docker_pull) else 1

    try:
        # Create configuration using simplified factory method
        if not config:
            log.error("Unable to initialize nb-wrangler. Stopping...")
            return 1
        config.spec_file = spec = utils.uri_to_local_path(args.spec_uri)
        if not spec:
            log.error("Failed reading URI:", args.spec_uri)
            exit_code = 1
        else:
            notebook_wrangler = wrangler.NotebookWrangler()
            exit_code = notebook_wrangler.main()
            notebook_wrangler.logger.print_log_counters()
    except KeyboardInterrupt:
        return log.error("Operation cancelled by user")
    except Exception as e:
        exit_code = log.exception(e, "Failed:")
    return 1 if not exit_code else 0


if __name__ == "__main__":
    sys.exit(int(main()))
