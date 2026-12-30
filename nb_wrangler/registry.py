"""Docker registry interaction for pulling images and extracting specs."""

import subprocess
import fnmatch
import json
from typing import Optional
from urllib.parse import urljoin

import requests

from .config import WranglerConfigurable
from .logger import WranglerLoggable
from .environment import WranglerEnvable
from .constants import DEFAULT_REGISTRY, DEFAULT_PROJECT, PULL_TIMEOUT


class RegistryManager(WranglerConfigurable, WranglerLoggable, WranglerEnvable):
    """Manages interactions with Docker registries and images."""

    def __init__(self):
        super().__init__()

    def pull(self, image: str) -> bool:
        """Pull a Docker image from a registry."""
        image = self.resolve_image(image, preferred_prefix="nbw_")
        self.logger.info(f"Pulling Docker image: {image}")
        result = self.env_manager.wrangler_run(
            ["docker", "pull", image],
            check=False,
            output_mode="uncaught",
            timeout=PULL_TIMEOUT,
        )
        return self.env_manager.handle_result(
            result,
            f"Failed to pull Docker image {image}.",
            f"Successfully pulled Docker image {image}.",
        )

    @staticmethod
    def _image_name_without_tag(reference: str) -> str:
        """Return a Docker repository name without a tag or digest."""
        name = reference.split("@", 1)[0]
        slash = name.rfind("/")
        colon = name.rfind(":")
        return name[:colon] if colon > slash else name

    @classmethod
    def _canonical_image_name(cls, reference: str) -> str:
        """Normalize Docker Hub aliases without confusing registry ports/tags."""
        name = cls._image_name_without_tag(reference)
        for prefix in ("docker.io/", "index.docker.io/"):
            if name.startswith(prefix):
                name = name[len(prefix) :]
                break
        if "/" not in name:
            name = "library/" + name
        return name

    @staticmethod
    def _valid_image_digest(expected_digest) -> bool:
        """Return whether *expected_digest* is a bare Docker SHA-256 digest."""
        return bool(
            isinstance(expected_digest, str)
            and len(expected_digest) == 71
            and expected_digest.startswith("sha256:")
            and all(c in "0123456789abcdef" for c in expected_digest[7:])
        )

    def _pull_pinned_image(self, image_ref: str) -> bool:
        """Pull an exact image reference, returning False on failure."""
        pull_result = self.env_manager.wrangler_run(
            ["docker", "pull", image_ref],
            check=False,
            output_mode="uncaught",
            timeout=PULL_TIMEOUT,
        )
        if pull_result.returncode != 0:
            self.logger.error("Failed to pull the pinned base image.")
            return False
        return True

    def _inspect_repo_digests(self, image_ref: str):
        """Return Docker RepoDigests, or None after a failed/unclear inspection."""
        inspect_result = self.env_manager.wrangler_run(
            [
                "docker",
                "image",
                "inspect",
                "--format={{json .RepoDigests}}",
                image_ref,
            ],
            check=False,
            output_mode="separate",
        )
        if inspect_result.returncode != 0:
            self.logger.error("Failed to inspect the pinned base image.")
            return None
        try:
            repo_digests = json.loads(inspect_result.stdout)
        except (TypeError, ValueError):
            self.logger.error("Could not read the base image digest.")
            return None
        if not isinstance(repo_digests, list):
            self.logger.error("Could not read the base image digest.")
            return None
        return repo_digests

    def _repo_digests_match(
        self, repo_digests: list, expected_name: str, expected_digest: str
    ) -> bool:
        """Return whether any reported repository digest matches exactly."""
        for entry in repo_digests:
            if not isinstance(entry, str) or entry.count("@") != 1:
                continue
            entry_name, _, entry_digest = entry.rpartition("@")
            if (
                self._canonical_image_name(entry_name) == expected_name
                and entry_digest == expected_digest
            ):
                return True
        return False

    def _verify_image_digest(self, image_ref: str, expected_digest: str) -> bool:
        """Pull an exact image reference and verify its reported digest."""
        if not isinstance(image_ref, str) or image_ref.count("@") != 1:
            return self.logger.error("Base image reference does not match its digest.")
        name, _, digest = image_ref.rpartition("@")
        if (
            not name
            or digest != expected_digest
            or not self._valid_image_digest(expected_digest)
        ):
            return self.logger.error("Base image reference does not match its digest.")
        if not self._pull_pinned_image(image_ref):
            return False
        repo_digests = self._inspect_repo_digests(image_ref)
        if repo_digests is None:
            return False
        if self._repo_digests_match(
            repo_digests, self._canonical_image_name(name), expected_digest
        ):
            return self.logger.info("Verified pinned base image digest.")
        return self.logger.error("Base image digest does not match base.image.digest.")

    def cat_spec(self, image: str, spec_path: Optional[str] = None) -> Optional[str]:
        """Extract and return the content of a spec file from a Docker image."""
        image = self.resolve_image(image, preferred_prefix="nbs_")

        # If no path provided, try a list of common locations
        paths_to_try = (
            [spec_path] if spec_path else ["/spec.yaml", "/nbw-wrangler-spec.yaml"]
        )

        self.logger.info(f"Extracting spec from Docker image: {image}")

        # 1. Create a temporary container
        result = self.env_manager.wrangler_run(
            ["docker", "create", image, "/bin/true"],
            check=False,
            output_mode="separate",
        )
        if result.returncode != 0:
            self.logger.error(
                f"Failed to create temporary container from {image}: {result.stderr}"
            )
            return None

        container_id = result.stdout.strip()

        try:
            for path in paths_to_try:
                self.logger.debug(f"Attempting to extract {path}...")
                content = self._extract_file(container_id, path)
                if content:
                    return content

            self.logger.error(
                f"Could not find a wrangler spec in {image}. Tried paths: {paths_to_try}"
            )
            return None

        finally:
            # 3. Remove the temporary container
            self.env_manager.wrangler_run(
                ["docker", "rm", container_id], check=False, output_mode="separate"
            )

    def list_specs(self, shorthand: str) -> list[str]:
        """List all spec names matching the shorthand/glob from the registry."""
        if not shorthand:
            return []

        registry, project, tag_pattern = self._parse_shorthand(shorthand)

        try:
            tags = self._list_tags(registry, project)
        except Exception as e:
            self.logger.error(f"Failed to list tags for {registry}/{project}: {e}")
            return []

        pattern = tag_pattern
        if tag_pattern.startswith("_"):
            pattern = "*" + tag_pattern

        # Specs are prefixed with nbs_
        preferred_prefix = "nbs_"
        matches = self._match_tags(tags, pattern, preferred_prefix, auto_glob=True)

        # When the pattern wasn't already prefixed, keep only nbs_ tags
        if not pattern.startswith(preferred_prefix):
            matches = [t for t in matches if t.startswith(preferred_prefix)]

        return matches

    def resolve_image(self, shorthand: str, preferred_prefix: str = "") -> str:
        """Resolve a shorthand image name or tag to a full URI.

        Examples:
            _40 -> ghcr.io/spacetelescope/nb-wrangler:nbw_*_40
            RomanNexus*_40 -> ghcr.io/spacetelescope/nb-wrangler:nbw_RomanNexus*_40
            myorg/myproj:tag -> ghcr.io/myorg/myproj:tag
        """
        if not shorthand:
            return ""

        # Full URIs are returned as-is
        if "://" in shorthand or (shorthand.count("/") >= 2 and ":" in shorthand):
            return shorthand

        registry, project, tag_pattern = self._parse_shorthand(shorthand)

        if self._needs_tag_lookup(tag_pattern, shorthand, preferred_prefix):
            resolved = self._resolve_tag_from_registry(
                shorthand, registry, project, tag_pattern, preferred_prefix
            )
            if resolved:
                return resolved

        # Fallback: assemble literal URI
        literal_tag = shorthand if ":" not in shorthand else tag_pattern
        return f"{registry}/{project}:{literal_tag}"

    # -- Parsing / matching helpers -------------------------------------

    def _parse_shorthand(self, shorthand: str) -> tuple[str, str, str]:
        """Parse a shorthand image spec into (registry, project, tag_pattern).

        Handles forms like:
            _40                       -> (DEFAULT_REGISTRY, DEFAULT_PROJECT, "_40")
            myproject:latest          -> (DEFAULT_REGISTRY, DEFAULT_PROJECT/myproject, "latest")
            myorg/myproj:tag          -> (DEFAULT_REGISTRY, myorg/myproj, "tag")
            ghcr.io/myorg/myproj:tag  -> (ghcr.io, myorg/myproj, "tag")
        """
        registry = DEFAULT_REGISTRY
        project = DEFAULT_PROJECT
        tag_pattern = shorthand

        if ":" in shorthand:
            path, tag_pattern = shorthand.split(":", 1)
            if "/" in path:
                parts = path.split("/")
                if "." in parts[0] or len(parts) > 2:
                    registry = parts[0]
                    project = "/".join(parts[1:])
                else:
                    project = path
            else:
                if "/" in project:
                    project = f"{project.split('/')[0]}/{path}"
                else:
                    project = path

        return registry, project, tag_pattern

    @staticmethod
    def _needs_tag_lookup(
        tag_pattern: str, shorthand: str, preferred_prefix: str
    ) -> bool:
        """Return True if tags must be listed from the registry to resolve."""
        return (
            "*" in tag_pattern
            or "?" in tag_pattern
            or tag_pattern.startswith("_")
            or (":" not in shorthand and bool(preferred_prefix))
        )

    def _match_tags(
        self,
        tags: list[str],
        pattern: str,
        preferred_prefix: str = "",
        *,
        auto_glob: bool = False,
    ) -> list[str]:
        """Match *tags* against *pattern*, trying *preferred_prefix* first.

        When *preferred_prefix* is given and *pattern* does not already
        start with it, the prefix is prepended before matching.  If
        *auto_glob* is true and the prefix pattern has no wildcard, a
        trailing ``*`` is appended.  A direct match on *pattern* is
        tried as a fallback.  Returns a sorted list of matches.
        """
        matches: list[str] = []
        if preferred_prefix and not pattern.startswith(preferred_prefix):
            prefix_pattern = preferred_prefix + pattern
            if auto_glob and not any(c in prefix_pattern for c in "*?"):
                prefix_pattern += "*"
            matches = [t for t in tags if fnmatch.fnmatch(t, prefix_pattern)]

        if not matches:
            matches = [t for t in tags if fnmatch.fnmatch(t, pattern)]

        matches.sort()
        return matches

    def _resolve_tag_from_registry(
        self,
        shorthand: str,
        registry: str,
        project: str,
        tag_pattern: str,
        preferred_prefix: str,
    ) -> Optional[str]:
        """List tags from the registry and return the best matching full URI."""
        try:
            tags = self._list_tags(registry, project)
        except Exception as e:
            self.logger.debug(f"Failed to list tags for {registry}/{project}: {e}")
            return None

        if not tags:
            return None

        pattern = "*" + tag_pattern if tag_pattern.startswith("_") else tag_pattern
        matches = self._match_tags(tags, pattern, preferred_prefix)
        if not matches:
            return None

        tag = matches[-1]
        self.logger.info(f"Resolved shorthand '{shorthand}' to tag '{tag}'")
        return f"{registry}/{project}:{tag}"

    def _list_tags(self, registry: str, project: str) -> list[str]:
        """List tags for a repository in a registry."""
        if registry == "ghcr.io":
            return self._list_ghcr_tags(project)
        # Add support for other registries if needed
        return []

    def _list_ghcr_tags(self, repository: str) -> list[str]:
        """List all tags from GHCR using the V2 API, following pagination.

        The registry pages the tags list via ``Link: ...; rel="next"``
        headers; a single request only sees the first page, silently
        dropping any tags beyond it (so ``--docker-list`` globs can miss
        matches).  GHCR issues *relative* next URLs, so each link is
        resolved against the response URL; a seen-URL guard stops the
        walk if the registry ever cycles.
        """
        headers = {"Authorization": f"Bearer {self._ghcr_pull_token(repository)}"}
        tags: list[str] = []
        seen: set[str] = set()
        url: Optional[str] = f"https://ghcr.io/v2/{repository}/tags/list"
        while url and url not in seen:
            seen.add(url)
            resp = requests.get(url, headers=headers, timeout=10)
            resp.raise_for_status()
            tags.extend(resp.json().get("tags") or [])
            url = self._next_page_url(resp)
        return tags

    def _ghcr_pull_token(self, repository: str) -> Optional[str]:
        """Get an anonymous pull token for a GHCR repository."""
        token_url = f"https://ghcr.io/token?scope=repository:{repository}:pull"
        resp = requests.get(token_url, timeout=10)
        resp.raise_for_status()
        return resp.json().get("token")

    @staticmethod
    def _next_page_url(resp: requests.Response) -> Optional[str]:
        """Return the absolute URL of the next GHCR tags page, if any.

        GHCR's ``Link`` headers carry *relative* next URLs (e.g.
        ``/v2/<repo>/tags/list?last=...``), which must be resolved
        against the response URL before they can be requested.
        """
        next_url = resp.links.get("next", {}).get("url")
        return urljoin(resp.url, next_url) if next_url else None

    def _extract_file(self, container_id: str, path: str) -> Optional[str]:
        """Helper to extract a single file from a container."""
        try:
            cp_process = subprocess.Popen(
                ["docker", "cp", f"{container_id}:{path}", "-"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            tar_process = subprocess.Popen(
                ["tar", "xO"],
                stdin=cp_process.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            stdout, tar_stderr = tar_process.communicate()
            cp_stderr = cp_process.stderr.read().decode() if cp_process.stderr else ""
            cp_process.wait()

            if tar_process.returncode == 0 and cp_process.returncode == 0:
                return stdout

            self.logger.debug(
                f"Failed to extract {path}: cp_err={cp_stderr.strip()}, tar_err={tar_stderr.strip()}"
            )
            return None

        except Exception as e:
            self.logger.debug(f"Exception extracting {path}: {e}")
            return None
