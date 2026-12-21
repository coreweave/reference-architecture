# /// script
# requires-python = ">=3.12"
# dependencies = ["cwsandbox[wandb]==1.28.0"]
# ///
"""Run the PR #42 regression and its historical repair in a live serverless CPU sandbox."""

import argparse
from pathlib import PurePosixPath

from cwsandbox import AuthConfig, AuthStrategy, NetworkOptions, Sandbox
from prepare import NOTEBOOK, START, TASK, git
from verify_patch import FIX

WORK = PurePosixPath("/tmp/pr42-work")


def new_worker(auth: AuthConfig, tag: str, *, suppress_wandb_token: bool = False) -> Sandbox:
    """Create the disposable CPU worker used by both PR #42 runs."""
    return Sandbox.run(
        "sleep",
        "300",
        auth=auth,
        container_image="python:3.12-slim",
        placement_mode="serverless",
        resources={"cpu": "1", "memory": "1Gi"},
        max_lifetime_seconds=300,
        network=NetworkOptions(deny_egress=True),
        environment_variables={"WANDB_API_KEY": ""} if suppress_wandb_token else {},
        tags=[tag],
    )


def stage_inputs(sandbox: Sandbox, original: bytes) -> None:
    """Copy the three public inputs to a new worker."""
    notebook = WORK / NOTEBOOK
    sandbox.exec(["mkdir", "-p", str(notebook.parent)], check=True, timeout_seconds=30).result()
    for name in ("TASK.md", "check.py"):
        sandbox.write_file(str(WORK / name), (TASK / "agent" / name).read_bytes(), timeout_seconds=30).result()
    sandbox.write_file(str(notebook), original, timeout_seconds=30).result()


def run(auth: AuthStrategy) -> None:
    """Send only the public task inputs and run the same check on both revisions."""
    original = git(TASK, "show", f"{START}:{NOTEBOOK}")
    repaired = git(TASK, "show", f"{FIX}:{NOTEBOOK}")
    notebook = WORK / NOTEBOOK
    with new_worker(auth, "pr42-security-review") as sandbox:
        print(f"Sandbox {sandbox.sandbox_id}", flush=True)
        stage_inputs(sandbox, original)
        for revision, code, marker in (
            (START, 1, "setup invokes pip install"),
            (FIX, 0, "PASS: notebook parses"),
        ):
            if revision == FIX:
                sandbox.write_file(str(notebook), repaired, timeout_seconds=30).result()
            result = sandbox.exec(["python3", "-I", "-B", "check.py"], cwd=str(WORK), timeout_seconds=30).result()
            output = (result.stderr + result.stdout).strip()
            print(f"{revision[:8]} exit={result.returncode}: {output}", flush=True)
            if result.returncode != code or marker not in output:
                raise RuntimeError(f"Unexpected result for {revision}")
    print(f"Sandbox {sandbox.sandbox_id} after cleanup: {sandbox.get_status()}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auth", choices=("wandb", "coreweave_api_key"), default="wandb")
    run(AuthStrategy(parser.parse_args().auth))
