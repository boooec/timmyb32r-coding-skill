"""Read public GitHub files from one revision, without a checkout or user credentials."""

from http.client import HTTPException
import os
from pathlib import Path
import re
import subprocess
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


_TIMEOUT = 30
_MAX_BYTES = 1024**2


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(repo: str, paths: tuple[str, ...], directory: Path) -> tuple[str, dict[str, str]]:
    """Resolve HEAD once. Every path comes from the caller's fixed allowlist."""
    try:
        head = subprocess.check_output(
            ["git", "-c", "http.followRedirects=false", "ls-remote", "--exit-code",
             f"https://github.com/{repo}.git", "HEAD"],
            cwd=directory, timeout=_TIMEOUT, stderr=subprocess.PIPE,
            env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
                 "GIT_CEILING_DIRECTORIES": str(directory.resolve().parent)},
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Cannot resolve GitHub HEAD for {repo}") from error
    match = re.fullmatch(rb"([0-9a-f]{40})\tHEAD\n", head)
    if not match:
        raise ValueError(f"Invalid GitHub HEAD for {repo}")
    revision = match[1].decode("ascii")
    client = build_opener(ProxyHandler({}), _NoRedirect())
    files = {}
    for path in paths:
        url = f"https://raw.githubusercontent.com/{repo}/{revision}/{path}"
        try:
            with client.open(url, timeout=_TIMEOUT) as response:
                size = response.length
                data = response.read(_MAX_BYTES + 1)
            content = data.decode("utf-8")
        except (OSError, HTTPException, UnicodeDecodeError) as error:
            raise RuntimeError(f"Cannot read {repo}/{revision}/{path}") from error
        if (size is not None and size != len(data)) or len(data) > _MAX_BYTES:
            raise ValueError(f"Incomplete or oversized profile file {repo}/{revision}/{path}")
        if (not content.strip() or "\0" in content
                or content.startswith("version https://git-lfs.github.com/spec/")):
            raise ValueError(f"Invalid profile file {repo}/{revision}/{path}")
        files[path] = content
    return revision, files
