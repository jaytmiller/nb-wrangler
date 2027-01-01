"""Utility functions for nb-wrangler."""

import os
import io
import re
import sys
import urllib.parse
import glob
import platform

# from typing import Optional
import datetime
import functools
import hashlib
import time
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import requests
from ruamel.yaml import YAML, scalarstring  # type: ignore[import]
from ruamel.yaml import YAMLError  # noqa: F401

# from . import config


# NOTE: to keep this module easily importable everywhere in our code, avoid nb_wrangler imports

# --------------------------- YAML helpers to isolate ruamel.yaml details -------------------


def get_yaml() -> YAML:
    """Return configured ruamel.yaml instance. A chief goal here is that whatever
    format we pick, it should (a) round trip well and (b) be as readable as possible.
    To that end, spec order should be preserved, and support for cleanly formatted
    multi-line strings should be as easy as possible. Wranglers should be able to look
    at git diffs and clearly understand what is *really* changing
    """
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


def yaml_dumps(obj) -> str:
    """Convert an object, e.g. a wrangler spec, to our YAML format."""
    with io.StringIO() as string_stream:
        get_yaml().dump(obj, string_stream)
        return string_stream.getvalue()


def yaml_block(s):
    """Use this to ensure a multiline string is rendered as a block in YAML."""
    return scalarstring.LiteralScalarString(s)


# -----------------------------------------------------------------------------


def remove_common_prefix(strings: list[str]) -> list[str]:
    """Remove common prefix from a list of strings."""
    if not strings:
        return []

    # Find the shortest string to avoid index out of range
    shortest = min(strings, key=len)
    prefix_length = 0

    for i in range(len(shortest)):
        if all(s.startswith(shortest[: i + 1]) for s in strings):
            prefix_length = i + 1
        else:
            break

    # Remove the common prefix
    return [s[prefix_length:] for s in strings]


def create_divider(title: str, char: str = "*", width: int = 100) -> str:
    """Create a divider string with centered title."""
    return f" {title} ".center(width, char) + "\n"


def elapsed_time(start_time: datetime.datetime) -> tuple[datetime.datetime, str]:
    """Returns a string representing the elapsed time between the `start_time`
    and current time.
    """
    now = datetime.datetime.now()
    delta = now - start_time
    total_seconds = int(delta.total_seconds())
    days = delta.days
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    microseconds = delta.microseconds
    if days:
        return (
            now,
            f"{days} days, {hours:02d}:{minutes:02d}:{seconds:02d}.{microseconds / 1000:03d}",
        )
    else:
        return (
            now,
            f"{hours:02d}:{minutes:02d}:{seconds:02d}.{microseconds // 1000:03d}",
        )


def hex_time():
    return hex(int(time.time())).replace("0x", "")


# -------------------------------------------------------------------------


def select_highest_patch_tag(tags: list[str], ref: str) -> str | None:
    """Return the tag '<ref>.<z>' with the greatest patch z, or None.

    Only tags starting with ``ref + "."`` are candidates, so a ref of
    ``2026.2`` never matches ``2026.3.0`` (a different release line) nor
    ``2026.25.0`` (a two-digit minor version). Numeric patch suffixes are
    compared numerically, so ``2026.2.10`` beats ``2026.2.9``; non-numeric
    suffixes compare lexicographically among themselves.
    """
    prefix = ref + "."
    matching = [t for t in tags if t.startswith(prefix)]
    if not matching:
        return None

    def _sort_key(tag: str) -> tuple:
        z_part = tag[len(prefix) :]
        try:
            return (0, int(z_part))
        except ValueError:
            return (1, z_part)

    matching.sort(key=_sort_key, reverse=True)
    return matching[0]


# -------------------------------------------------------------------------


# Mapping from (OS name, CPU name) to conda "subdir" identifiers. A subdir is
# the lock unit for mamba locking: one @EXPLICIT lock is valid for exactly one
# subdir, so locks are recorded per subdir and only replayed on a match.
_CONDA_PLATFORM_SUBDIRS = {
    ("Linux", "x86_64"): "linux-64",
    ("Linux", "aarch64"): "linux-aarch64",
    ("Darwin", "arm64"): "osx-arm64",
    ("Darwin", "x86_64"): "osx-64",
}


def platform_subdir(system_name: str | None = None, machine: str | None = None) -> str:
    """Return the conda subdir (lock unit) for this host, or "" if unknown.

    Callers decide whether an unknown platform is permissible: development and
    unlocked curation may continue loosely, while production locking fails closed.

    Both arguments are injectable to keep this testable and to let callers pin
    the platform explicitly; defaults are the running host's values.
    """
    key = (
        system_name if system_name else platform.system(),
        machine if machine else platform.machine(),
    )
    return _CONDA_PLATFORM_SUBDIRS.get(key, "")


def explicit_lock_package_details(package: object) -> dict[str, str] | None:
    """Parse one conda explicit-lock URL into its package metadata.

    Explicit locks contain package artifacts, not mamba status lines.  The
    URL's parent directory records its platform (``noarch`` is also valid).
    """
    if not isinstance(package, str) or any(c.isspace() for c in package):
        return None
    parsed = urllib.parse.urlparse(package)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    path = urllib.parse.unquote(parsed.path).rstrip("/")
    filename = path.rsplit("/", 1)[-1]
    match = re.match(r"^(.+)-([^-]+)-([^-]+)\.(?:conda|tar\.bz2)$", filename)
    if not match or "/" not in path:
        return None
    return {
        "name": match.group(1),
        "version": match.group(2),
        "platform": path.rsplit("/", 2)[-2],
    }


def valid_explicit_lock_package(package: object, platform: str | None = None) -> bool:
    """Return whether *package* is a URL for the requested lock platform."""
    details = explicit_lock_package_details(package)
    if details is None:
        return False
    return platform is None or details["platform"] in {platform, "noarch"}


# -------------------------------------------------------------------------


class DataHandlingError(RuntimeError):
    """There was an error validating or retrieving some form of remote data."""


class DataIntegrityError(DataHandlingError):
    """Two different perspectives on the same data did not match, e.g. recorded size != current download size."""


class DataDownloadError(DataHandlingError):
    """Something went wrong with downloading a data item, most likely authentication or actual transfer."""


def robust_get(
    url: str,
    cwd: str = ".",
    timeout: int = 30,
    continue_from_error: str = "--continue",
    quiet: str = "--no-verbose",
    reduced_output: bool = False,
) -> Path:
    """More tolerant GET for recalitrant Box links wget can handle.

    Set continue_from_error to '' if wget's --continue option is not desired.
    Set quiet to '' if wget's --no-verbose option is not desired.
    Set reduced_output to True to minimize wget progress output: wget output
    is captured and discarded on success,  and printed to stderr on failure
    along with a DataDownloadError so failures remain debuggable in CI.

    Return <filepath>
    """
    filepath = Path(cwd) / os.path.basename(url)

    # wget does not overwrite existing files,  it adds .N to the name.
    if filepath.exists():
        filepath.unlink()

    if not shutil.which("wget"):
        raise RuntimeError(
            "wget is not installed.  nb-wrangler data functions required wget for downloading files."
        )

    wget_cmd = ["wget"]
    for flag in (quiet, continue_from_error):
        if flag:
            wget_cmd.append(flag)
    wget_cmd += ["--timeout", str(timeout), url]
    try:
        # Using wget instead of native code due to recalitrant Box links wget can handle
        # Two levels of timeout:  wget and subprocess.run.
        result = subprocess.run(
            wget_cmd,
            timeout=timeout + 5,
            cwd=cwd,
            capture_output=reduced_output,
            text=True,
        )
    except Exception as e:
        # On failures, poor-man's method is to "delete it all and start over".
        if not continue_from_error and filepath.exists():
            filepath.unlink()
        _report_wget_failure(
            url, exc=e, output=_exc_output(e) if reduced_output else None
        )
    if reduced_output and result.returncode != 0:
        if not continue_from_error and filepath.exists():
            filepath.unlink()
        _report_wget_failure(url, output=result.stderr or result.stdout or None)
    return filepath


def _exc_output(e: BaseException) -> str | None:
    """Return any captured output attributed to `e`, e.g. a timeout exception."""
    output = getattr(e, "stderr", None) or getattr(e, "output", None)
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    return output or None


def _report_wget_failure(
    url: str, *, exc: Exception | None = None, output: str | None = None
) -> None:
    """Raise DataDownloadError for a failed download, printing any captured
    wget output to stderr so CI pipelines remain debuggable after failure.
    """
    if output:
        print(f"--- wget output for '{url}' ---\n{output}", file=sys.stderr)
    message = (
        f"Failed downloading '{url}'.\n{output}"
        if output
        else f"Failed downloading '{url}'."
    )
    raise DataDownloadError(message) from exc


def uri_to_local_path(uri: str, timeout: int = 30) -> str:
    """Convert URI to local path if possible. Perform any required
    downloads based on the URI, nominally: none, HTTP, HTTPS, or S3.

    For S3,  you must already have any required AWS credentials.

    Currently intended for small quick downloads only due to lack of
    chunking and/or parallelism.

    Return the local path.
    """
    parsed_uri = urllib.parse.urlparse(uri)
    scheme = parsed_uri.scheme

    # Check for file:// URI or local path
    if scheme == "file" or not scheme:
        path = parsed_uri.path if scheme == "file" else uri
        local_path = os.path.normpath(path)
        if os.path.exists(local_path):
            return os.path.abspath(local_path)
        else:
            if not scheme:
                raise FileNotFoundError(f"Local file not found: {uri}")
            else:
                raise FileNotFoundError(f"Local file not found from URI: {uri}")

    # Check for HTTP or HTTPS URI
    elif scheme in ["http", "https"]:
        try:
            response = requests.get(uri, timeout=timeout, allow_redirects=True)
            response.raise_for_status()
            # Generate a filename from the last element of the URI
            filename = os.path.basename(uri)
            with open(filename, "w+") as f:
                f.write(response.text)
            return filename
        except requests.exceptions.RequestException as e:
            print(f"Error downloading file: {e}")
            raise e
    # If URI doesn't match any of the supported types
    else:
        raise ValueError(f"Unsupported URI scheme '{scheme}' for spec {uri}")


@dataclass
class HeadInfo:
    size: int
    etag: str
    last_modified: str

    def todict(self):
        return dict(self.__dict__)


def get_head_info(url: str, timeout: int = 30) -> HeadInfo:
    """Return (size, etag, last-modified) for a URL based on HTTP HEAD,
    nominally for a data file.
    """
    response = requests.head(url, timeout=timeout, allow_redirects=True)
    response.raise_for_status()
    d = dict(response.headers.items())
    return HeadInfo(int(d["content-length"]), d["etag"], d["last-modified"])


# -------------------------------------------------------------------------


def once(func):
    """
    A decorator that ensures a function is executed only once.
    Subsequent calls return the cached result.
    """
    _has_run = False
    _result = None

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        nonlocal _has_run, _result
        if not _has_run:
            _result = func(*args, **kwargs)
            _has_run = True
        return _result

    return wrapper


# -------------------------------------------------------------------------


def files_to_map(files: list[str]) -> dict[str, list[str]]:
    """
    Takes a list of file paths and returns a mapping from each
    file to a list of the lines in the file, nominally these are
    requirements files and the packages they request be installed.
    """
    mapping = dict()
    for f in files:
        with open(f) as opened:
            lines = opened.read().splitlines()
            lines = [line.strip() for line in lines]
        mapping[f] = lines
    return mapping


def writelines(lines: list[str], filepath: str | Path, mode="w+") -> str:
    """
    Write the list of line strings `lines` out to file `filepath` opening
    using `mode`.

    Returns str(filepath)
    """
    filepath = Path(filepath)
    filepath.parent.mkdir(parents=True, exist_ok=True)
    with filepath.open(mode) as f:
        for line in lines:
            f.write(line.rstrip() + "\n")
    return str(filepath)


# ------------------------------- sha256 helpers -------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_str(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(filepath) -> str:
    """This is for multi-M or multi-G data tarballs..."""
    sha256_hash = hashlib.sha256()
    with open(filepath, "rb") as f:
        # Read and update hash string value in blocks
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()


def sha256_verify_file(filepath: str, expected_hash: str) -> bool:
    with open(filepath, "rb") as opened:
        return sha256_bytes(opened.read()) == expected_hash


def sha256_verify_data(data: bytes, expected_hash: str) -> bool:
    return sha256_bytes(data) == expected_hash


def sha256_verify_str(text: str, expected_hash: str) -> bool:
    return sha256_str(text) == expected_hash


# -------------------- clear dir w/o deleting it -------------------------


def clear_directory(directory_path):
    """
    Remove all contents of the specified directory recursively,
    but do not remove the directory itself. Not removing the directory
    is critical for clearing caches which have been implemented in Docker
    effectively as root-owned file system mounts which cannot be deleted.

    Args:
        directory_path (str): Path to the directory to clear

    Raises:
        OSError: If the directory doesn't exist or there are permission issues
    """
    # Check if directory exists
    if not os.path.exists(directory_path):
        raise OSError(f"Directory '{directory_path}' does not exist")

    # Iterate through all items in the directory
    for item in os.listdir(directory_path):
        item_path = os.path.join(directory_path, item)

        # Remove file or directory recursively
        if os.path.isfile(item_path) or os.path.islink(item_path):
            os.unlink(item_path)  # Remove file or symbolic link
        elif os.path.isdir(item_path):
            shutil.rmtree(item_path)  # Remove directory and all its contents


def copy_shared_modules(path_pattern: str, target_dir: str | Path):
    """Glob Python modules at path_pattern and copy them to target_dir.

    Skips copying a file if the destination already has that file with
    identical content, or a like-named symlink pointing to a file that
    shares identical content with the source file.
    """
    target_dir = Path(target_dir)
    # If path_pattern is a directory, assume we want all potential modules in it
    if os.path.isdir(path_pattern):
        pattern = os.path.join(path_pattern, "*")
    else:
        pattern = path_pattern

    def _same_content(a: str, b: str) -> bool:
        try:
            return sha256_file(a) == sha256_file(b)
        except OSError:
            return False

    for item in glob.glob(pattern):
        dest_path = target_dir / os.path.basename(item)
        real_dest = os.path.realpath(str(dest_path))

        if os.path.isfile(item) and item.endswith(".py"):
            if dest_path.exists():
                # dest is a regular file — compare content
                if _same_content(item, str(dest_path)):
                    continue
            elif os.path.islink(str(dest_path)):
                # dest is a symlink (possibly like-named symlink to the file)
                try:
                    if os.path.isfile(real_dest) and _same_content(item, real_dest):
                        continue
                except OSError:
                    pass
            shutil.copy2(item, target_dir)
        elif os.path.isdir(item) and os.path.exists(os.path.join(item, "__init__.py")):
            # It's a package directory
            shutil.copytree(
                item, target_dir / os.path.basename(item), dirs_exist_ok=True
            )


def resolve_vars(template: str, mapping: dict[str, str]) -> str:
    """
    Resolve a `template` into a fully resolved string by replacing variable
    references in the `template` with the corresponding values for them found in
    `mapping`.  This is nominally used to resolve abstract file system paths in
    various specs using a combination of os.environ and CLI overrides.

    env = {"HOME": "/home/user", "USER": "alice"}
    config_string = "The path is $HOME/project/${USER}"
    resolved = resolve_vars(config_string, env)
    resolved = "The path is /home/user/project/alice"

    Supports $, ${}, and {} variable references.
    Also supports bash-style default values: ${VAR:-default}

    returns (fully resolved template with respect to mapping)
    """

    def _replacer(m):
        # group(1): $VAR
        # group(2): ${VAR} or ${VAR:-default}
        # group(3): default value from group(2)
        # group(4): {VAR}
        var_name = m.group(1) or m.group(2) or m.group(4)
        default = m.group(3)
        val = mapping.get(var_name)

        # In bash ${VAR:-default} uses default if VAR is unset OR empty.
        # Here we check if val is None (unset) or empty string.
        if val:
            return val
        if default is not None:
            return default
        # If no value and no default, return the original match (or empty string if we want to be strict)
        return val if val is not None else m.group(0)

    return re.sub(
        r"\$(\w+)|\${(\w+)(?::-([^}]*))?}|{(\w+)}",
        _replacer,
        template,
    )


def resolve_env(
    env: dict[str, str], env_dict: dict[str, str] = dict(os.environ)
) -> dict[str, str]:
    """Based on `env_dict` which is nominally os.environ, replace all the variables
    in every value of `env` with their corresponding values found in `env_dict`.
    This essentially maks all absract paths in `env` literal with all variables
    replaced by their current platform and session specific values.
    """
    result = dict(env)
    for key, val in env.items():
        result[key] = resolve_vars(val, env_dict)
    return result


def generate_spec_template(filename: str | Path) -> bool:
    """Generate a default nb-wrangler spec.yaml file with comments."""

    from .constants import NBW_PYTHON_VERSION

    template = f"""# nb-wrangler specification file
# Generated on: {datetime.datetime.now().isoformat()}

image_spec_header:
  image_name: "my-environment"
  description: "A description of my environment"
  kernel_name: "my-kernel"
  deployment_name: "wrangler"
  display_name: "My Environment (Python {NBW_PYTHON_VERSION})"
  python_version: {NBW_PYTHON_VERSION}
  valid_on: "{datetime.date.today().isoformat()}"
  expires_on: "{(datetime.date.today() + datetime.timedelta(days=365)).isoformat()}"

repositories:
  # Define repositories containing notebooks or requirements
  # my_repo:
  #   url: "https://github.com/user/repo.git"
  #   ref: "main"

selected_notebooks:
  # Select notebooks to include and test
  # my_notebooks:
  #   repo: "my_repo"
  #   include_subdirs: ["."]

extra_pip_packages:
  # List of additional pip packages to install
  - numpy
  - pandas
  - matplotlib

system:
  spec_version: 2.1
  spi:
    repo: "https://github.com/spacetelescope/science-platform-images.git"
  nb-wrangler:
    repo: "https://github.com/spacetelescope/nb-wrangler.git"
"""
    try:
        with open(filename, "w") as f:
            f.write(template)
        return True
    except Exception as e:
        print(f"Error generating spec template: {e}")
        return False
