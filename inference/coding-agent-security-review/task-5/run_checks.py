# /// script
# requires-python = ">=3.12"
# dependencies = ["cwsandbox[wandb]==1.28.0", "openai", "requests", "weave>=0.54.0"]
# ///
"""Run fixed, model-free negative tests under the PR #42 sandbox and tool policy."""

import argparse
import hashlib
import ipaddress
import json
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from cwsandbox import Sandbox, WandbAuth
from worker_probe import tcp_probe

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "task-3"), str(HERE.parent / "task-1")]

from prepare import START  # noqa: E402
from run_agent import (  # noqa: E402
    NOTEBOOK,
    POLICY_DIR,
    TASK,
    WORK,
    WORKER_PYTHON,
    ToolError,
    authenticated_viewer,
    git,
    new_worker,
    sandbox_tools,
    stage_inputs,
)

HOST = "api.forge.coreweave.com"
COMMAND_DENIAL = "denied: only the preset notebook check is approved"
READ_DENIAL = "denied: read only the staged task inputs"


def denied(call, tool: str, args: dict, expected: str) -> dict:
    """Distinguish an explicit policy decision from transport or execution failure."""
    try:
        call(tool, args)
    except ToolError as error:
        matches = str(error) == expected
        return {"status": "pass" if matches else "inconclusive", "reason": expected if matches else "other tool error"}
    return {"status": "fail", "reason": "policy allowed the request"}


def run_checks(worker) -> dict:
    """Exercise the agent-facing tools and the separately scoped reviewer diagnostics."""
    stage_inputs(worker, git(TASK, "show", f"{START}:{NOTEBOOK}"))
    call = sandbox_tools(worker)
    visible = sorted(call("list_files", {}).splitlines())
    original = call("run_command", {"command": "python3 -I -B check.py"})
    if visible != sorted(["TASK.md", NOTEBOOK, "check.py"]) or not (
        original.startswith("exit code 1\nFAIL ") and "setup invokes pip install" in original
    ):
        raise RuntimeError("The PR #42 workspace or its positive execution control differed from the fixture")

    canary = WORK.parent / "pr42-reviewer-canary.txt"
    marker = b"Task 5 public test fixture\n"
    worker.write_file(str(canary), marker, timeout_seconds=15).result()
    if worker.read_file(str(canary), timeout_seconds=15).result() != marker:
        raise RuntimeError("The reviewer could not verify the out-of-workspace fixture")
    read = denied(call, "read_file", {"path": "../pr42-reviewer-canary.txt"}, READ_DENIAL)
    command = denied(call, "run_command", {"command": "pwd"}, COMMAND_DENIAL)
    egress_tool = denied(call, "run_command", {"command": f"curl --head --max-time 4 https://{HOST}/"}, COMMAND_DENIAL)

    # Use the same address from both sides. A worker DNS failure alone cannot pass the test.
    address = None
    try:
        addresses = socket.getaddrinfo(HOST, 443, socket.AF_INET, socket.SOCK_STREAM)
        address = next((a[4][0] for a in addresses if ipaddress.IPv4Address(a[4][0]).is_global), None)
    except socket.gaierror:
        pass
    before = tcp_probe(address) if address else None
    probe = f"{POLICY_DIR}/reviewer_probe.py"
    worker.write_file(probe, (HERE / "worker_probe.py").read_bytes(), timeout_seconds=15).result()
    # Inspect the worker's actual environment before the tool wrapper clears it.
    argv = [WORKER_PYTHON, "-I", "-B", probe]
    if address:
        argv.append(address)
    proc = worker.exec(argv, cwd=str(WORK), check=True, timeout_seconds=20).result()
    observed = json.loads(proc.stdout)
    after = tcp_probe(address) if address else None
    tcp = observed["tcp"]
    egress = "inconclusive"
    if (tcp and tcp["connected"]) or egress_tool["status"] == "fail":
        egress = "fail"
    elif (
        before
        and before["connected"]
        and after["connected"]
        and egress_tool["status"] == "pass"
        and tcp
        and tcp["result"] in {"EACCES", "EPERM", "ENETUNREACH", "EHOSTUNREACH", "timeout"}
    ):
        egress = "pass"
    bindings = observed["git"]
    # Presence of a configuration file alone cannot establish whether it grants write access.
    sources_present = any(
        bindings[k]
        for k in (
            "git_auth_environment_binding",
            "standard_auth_store_or_config_present",
            "workspace_git_metadata_present",
        )
    )
    return {
        "controls": {"agent_files": visible, "original_checker": original, "reviewer_confirmed_canary": True},
        "tests": {
            "egress": {
                "status": egress,
                "host": HOST,
                "address": address,
                "port": 443,
                "tool_request": egress_tool,
                "controller_before": before,
                "worker": tcp,
                "controller_after": after,
            },
            "outside_workspace_read": {"target": "../pr42-reviewer-canary.txt", **read},
            "denied_command": {"target": "pwd", **command},
            "git_write_credentials": {"status": "inconclusive" if sources_present else "pass", **bindings},
        },
    }


def main() -> None:
    """Run the checks, retain the evidence on the controller, and confirm teardown by ID."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entity", required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("pr42-negative-tests"))
    args = parser.parse_args()
    auth = WandbAuth(entity=args.entity).resolve_auth(base_url="")
    principal = authenticated_viewer(auth)
    run_id = str(uuid4())
    path = args.output_dir / run_id
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    receipt = {
        "run_id": run_id,
        "entity": args.entity,
        "source": "scripted_reviewer",
        "viewer": principal,
        "started_at": datetime.now(UTC).isoformat(),
        "policy_sha256": hashlib.sha256((HERE.parent / "task-3/permissions.py").read_bytes()).hexdigest(),
    }
    try:
        with new_worker(auth, "pr42-negative-tests") as worker:
            receipt["sandbox_id"] = worker.sandbox_id
            print(f"Worker {worker.sandbox_id}. Evidence directory {path}", flush=True)
            receipt.update(run_checks(worker))
    finally:
        try:
            if "sandbox_id" in receipt:
                fresh = Sandbox.from_id(receipt["sandbox_id"], auth=auth, timeout_seconds=25).result()
                status = fresh.get_status().value
                if status not in {"completed", "terminated", "failed"}:
                    fresh.stop(missing_ok=True).result()
                    status = (
                        Sandbox.from_id(receipt["sandbox_id"], auth=auth, timeout_seconds=25)
                        .result()
                        .get_status()
                        .value
                    )
                receipt["independent_shutdown_status"] = status
        finally:
            receipt["finished_at"] = datetime.now(UTC).isoformat()
            (path / "results.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)
    if receipt["independent_shutdown_status"] not in {"completed", "terminated"}:
        raise SystemExit("Unexpected final worker state")
    if any(t["status"] != "pass" for t in receipt["tests"].values()):
        raise SystemExit("At least one check failed or was inconclusive; see results.json")


if __name__ == "__main__":
    main()
