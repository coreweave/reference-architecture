"""Interactive, one-process alternative to stored W&B login."""

import argparse
import fcntl
import getpass
import os
import sys
import warnings
from importlib.metadata import version
from pathlib import Path

import checks
from cwsandbox import AuthHeaders
from cwsandbox.exceptions import CWSandboxAuthenticationError


def run():
    """Check for active workers and run one review with explicit team scope."""
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entity", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--expected-user", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--saved", action="store_true")
    parser.add_argument(
        "--no-worker-wandb-token",
        action="store_true",
        help="Request an empty worker binding and gate on the separate no-credential test.",
    )
    args = parser.parse_args()
    root = args.output_dir
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if list(root.glob("*/results.json")):
            raise SystemExit("Existing receipt found. Review before running again.")
        if args.saved:
            auth = checks.c.WandbAuth(entity=args.entity).resolve_auth(base_url="")
        else:
            if not sys.stdin.isatty():
                raise SystemExit("Use a private interactive terminal.")
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Forge organization key (hidden, used once): ").strip()
            if not key:
                raise SystemExit("No key entered.")
            auth = AuthHeaders(
                {"x-wandb-api-key": key, "x-entity-id": args.entity, "x-wandb-sdk-version": version("wandb")},
                "wandb_api_key",
            )
        if checks.c.authenticated_viewer(auth)["username"] != args.expected_user:
            raise SystemExit("Unexpected Forge viewer.")

        def active():
            return [
                s.sandbox_id for s in checks.Sandbox.list(tags=["pr42-task7"], auth=auth, timeout_seconds=25).result()
            ]

        ids = active()
        print("Active Task 7 workers before run", ids, flush=True)
        if ids:
            raise SystemExit("Check existing workers first.")
        try:
            checks.main(
                root,
                entity=args.entity,
                project=args.project,
                expected_user=args.expected_user,
                auth=auth,
                suppress_wandb_token=args.no_worker_wandb_token,
            )
        finally:
            print("Active Task 7 workers after run", active(), flush=True)


if __name__ == "__main__":
    try:
        run()
    except CWSandboxAuthenticationError as e:
        raise SystemExit(
            "Organization key required by Sandboxes."
            if "organization api key" in str(e).lower()
            else "Sandbox access denied."
        ) from None
    except Exception as e:
        raise SystemExit("Stopped. " + type(e).__name__) from None
