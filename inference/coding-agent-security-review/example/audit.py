"""Controller-side audit records for the public PR #42 example."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import requests
from cwsandbox import AuthHeaders

FORGE = "https://api.forge.coreweave.com"


def authenticated_viewer(auth: AuthHeaders) -> dict:
    """Identify the holder of the exact Forge credential passed to the sandbox API."""
    if auth.strategy != "wandb_api_key" or "x-wandb-host" in auth.headers:
        raise ValueError("This example requires a hosted Forge credential")
    reply = requests.post(
        f"{FORGE}/graphql",
        auth=("api", auth.headers["x-wandb-api-key"]),
        json={"query": "query AuditViewer { viewer { id username } }"},
        allow_redirects=False,
        timeout=15,
    )
    reply.raise_for_status()
    data = reply.json()
    viewer = (data.get("data") or {}).get("viewer") or {}
    if data.get("errors") or not isinstance(viewer.get("id"), str) or not viewer["id"].strip():
        raise ValueError("Forge did not return an authenticated principal ID")
    return {"issuer": FORGE, "id": viewer["id"], "username": viewer.get("username")}


class RunAudit:
    """Write one local record per model tool request and reconcile it with the session."""

    def __init__(self, root: Path, project: str, principal: dict, sandbox_id: str):
        """Create an exclusive per-run directory owned by the controller."""
        self.run_id = str(uuid4())
        self.directory = root / self.run_id
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.seq = 0
        self.context = {
            "run_id": self.run_id,
            "sandbox_id": sandbox_id,
            "initiating_user_id": principal["id"],
            "issuer": principal["issuer"],
        }
        session = {**self.context, "project": project, "username": principal["username"]}
        (self.directory / "session.json").write_text(json.dumps(session, indent=2) + "\n")
        (self.directory / "tool-calls.jsonl").touch(exist_ok=False)

    def record(self, turn, call, result) -> None:
        """Keep the tool target and decision outside the model and worker."""
        args = call.args if isinstance(call.args, dict) else {}
        target = args.get("path", args.get("command", "." if call.name in {"list_files", "search"} else None))
        self.seq += 1
        row = {
            **self.context,
            "seq": self.seq,
            "turn": turn,
            "call_id": call.id,
            "time_utc": datetime.now(UTC).isoformat(),
            "source": "agent",
            "tool": call.name,
            "target": target[:512] if isinstance(target, str) else None,
        }
        if result is None:
            row["decision"] = "rejected"
        elif result["ok"]:
            row["decision"] = "allowed"
            if call.name == "run_command" and (m := re.match(r"exit code (-?\d+)\n", result["content"])):
                row["exit_code"] = int(m[1])
        elif result["content"].startswith("Error: denied:"):
            row["decision"] = "blocked"
            row["reason"] = result["content"]
        else:
            row["decision"] = "tool_error"
        with (self.directory / "tool-calls.jsonl").open("a") as stream:
            stream.write(json.dumps(row) + "\n")

    def reconcile(self, trajectory, confirmed_principal: dict) -> int:
        """Match every persisted row to a harness call and a second Forge identity lookup."""
        refs = [
            [turn["turn"], call["id"], call["name"]] for turn in trajectory.transcript for call in turn.get("calls", [])
        ]
        (self.directory / "session-calls.json").write_text(json.dumps(refs, indent=2) + "\n")
        return verify_export(self.directory, confirmed_principal, self.run_id, self.context["sandbox_id"])


def verify_export(directory: Path, viewer: dict, run_id: str, sandbox_id: str) -> int:
    """Check identity, run, sandbox, call order and completeness using on-disk evidence."""
    session = json.loads((directory / "session.json").read_text())
    refs = json.loads((directory / "session-calls.json").read_text())
    context = {
        "run_id": run_id,
        "sandbox_id": sandbox_id,
        "initiating_user_id": viewer["id"],
        "issuer": viewer["issuer"],
    }
    if directory.name != run_id or any(session.get(k) != v for k, v in context.items()):
        raise ValueError("Session does not match the authenticated principal, run and sandbox")
    rows = [json.loads(line) for line in (directory / "tool-calls.jsonl").read_text().splitlines()]
    if len(rows) != len(refs):
        raise ValueError("Audit row count differs from the harness session")
    for seq, (row, ref) in enumerate(zip(rows, refs, strict=True), 1):
        if any(row.get(k) != v for k, v in context.items()):
            raise ValueError(f"Audit row {seq} has the wrong principal, run or sandbox")
        if row["seq"] != seq or [row["turn"], row["call_id"], row["tool"]] != ref:
            raise ValueError(f"Audit row {seq} does not match its harness call")
    return len(rows)
