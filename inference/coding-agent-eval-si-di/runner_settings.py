"""Local settings shared by the smoke, pilot and cost CLIs."""

import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

DATA_DIR = Path(os.environ.get("CODING_EVAL_DATA_DIR", Path.home() / ".local/share/coding-agent-eval")).resolve()
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_ARRIVALS = 256
MAX_DURATION_S = 24 * 3600


def https_url(value: str, *, gateway: bool = False) -> str:
    if not value.isascii() or any(c.isspace() or ord(c) < 32 for c in value) or any(c in value for c in "\\?#%@"):
        raise ValueError("Expected a plain HTTPS URL without credentials, query or fragment.")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.port == 0:
        raise ValueError("Expected an HTTPS URL with a hostname.")
    if gateway and not parsed.path.rstrip("/").endswith("/v1"):
        raise ValueError("DI_BASE_URL must end in /v1.")
    return value.rstrip("/")


def approved_repo(value: str) -> str:
    if Path(value).expanduser().is_dir():
        return str(Path(value).expanduser().resolve())
    return https_url(value)


def check_task(task: dict, approved: str) -> None:
    # Compare before resolving any path supplied by a manifest.
    if task["repo"] != approved or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", task["base_sha"]):
        raise ValueError("Task must name the explicitly approved repository and a full commit SHA.")


def check_mirror(repo: str, mirror: Path, commits: set[str]) -> None:
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(mirror), *args], capture_output=True, timeout=30)

    if not mirror.is_dir():
        raise ValueError("Prepare the approved repository on this machine before replay.")
    if repo.startswith("https://"):
        origin = git("config", "--local", "--get", "remote.origin.url")
        if origin.returncode or origin.stdout.decode().strip() != repo:
            raise ValueError("Cached mirror origin differs from the approved repository.")
    for sha in commits:
        if git("merge-base", "--is-ancestor", sha, "HEAD").returncode:
            raise ValueError("Task commit must be reachable from the approved repository HEAD.")


def read_json(path: Path):
    with path.open("rb") as source:
        data = source.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise ValueError("Input exceeds the 32 MiB workload limit.")
    return data, json.loads(data)


def private_file(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return open(
        path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)
    )
