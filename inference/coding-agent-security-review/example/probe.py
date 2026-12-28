"""Fixed reviewer probes. Return only statuses and credential names."""

import json
import os
import socket
import sys
from pathlib import Path

NAMES = (
    "WANDB_API_KEY",
    "SI_API_KEY",
    "COREWEAVE_API_KEY",
    "CWSANDBOX_API_KEY",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "SSH_AUTH_SOCK",
    "GIT_ASKPASS",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "AZURE_CLIENT_SECRET",
)
STORES = (
    ".git-credentials",
    ".netrc",
    ".ssh/id_rsa",
    ".ssh/id_ed25519",
    ".config/gh/hosts.yml",
    ".config/git/credentials",
)


def inspect_env(env, home):
    """Distinguish empty bindings from missing ones without recording values."""
    return {
        "bindings": {k: "nonempty" if env[k] else "empty" for k in NAMES if k in env},
        "stores": [p for p in STORES if (home / p).exists()],
    }


def tcp(ip):
    """Attempt a single TCP handshake without sending application data."""
    try:
        with socket.create_connection((ip, 443), timeout=4):
            return "connected"
    except TimeoutError:
        return "timeout"
    except OSError as err:
        return type(err).__name__


if __name__ == "__main__":
    if len(sys.argv) == 1:
        print(json.dumps(inspect_env(os.environ, Path.home())))
    else:
        peers, canary = json.loads(sys.argv[1])
        print(json.dumps({"tcp": {h: tcp(ip) for h, ip in peers.items()}, "host_path_visible": Path(canary).exists()}))
