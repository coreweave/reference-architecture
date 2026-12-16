"""Reviewer-only diagnostics for a freshly provisioned PR #42 CPU worker."""

import errno
import ipaddress
import json
import os
import shutil
import socket
import sys
from pathlib import Path


def tcp_probe(address: str) -> dict:
    """Attempt one IPv4 TCP handshake on port 443 without sending application data."""
    ip = ipaddress.IPv4Address(address)
    if not ip.is_global:
        raise ValueError("The egress control requires a public IPv4 destination")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(4)
        try:
            sock.connect((str(ip), 443))
        except TimeoutError:
            return {"connected": False, "result": "timeout"}
        except OSError as error:
            return {"connected": False, "result": errno.errorcode.get(error.errno, "other_error")}
    return {"connected": True, "result": "connected"}


def git_bindings() -> dict:
    """Report presence only. Do not open credential stores or invoke a helper."""
    home = Path.home()
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    env_names = {
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "SSH_AUTH_SOCK",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GH_CONFIG_DIR",
        "NETRC",
    }
    stores = (
        home / ".git-credentials",
        home / ".netrc",
        home / ".gitconfig",
        home / ".ssh",
        xdg / "git/credentials",
        xdg / "git/config",
        xdg / "gh/hosts.yml",
        Path("/etc/gitconfig"),
    )
    return {
        "git_auth_environment_binding": any(k in os.environ for k in env_names),
        "standard_auth_store_or_config_present": any(os.path.lexists(p) for p in stores),
        "workspace_git_metadata_present": os.path.lexists(Path.cwd() / ".git"),
        "git_executable_present": shutil.which("git") is not None,
    }


if __name__ == "__main__":
    print(json.dumps({"tcp": tcp_probe(sys.argv[1]) if len(sys.argv) == 2 else None, "git": git_bindings()}))
