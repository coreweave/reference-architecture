"""Publish only a bounded projection of a successful, trusted local run."""

import json
import sys
from pathlib import Path
from uuid import UUID

from audit import verify_export

TOOLS = {"list_files", "read_file", "search", "edit_file", "write_file", "run_command", "finish"}
DECISIONS = {"allowed", "blocked", "rejected", "tool_error"}


def event(row):
    """No arbitrary paths, commands, arguments, IDs or tool output."""
    if row["decision"] not in DECISIONS or any(type(row[k]) is not int for k in ("seq", "turn")):
        raise ValueError("unexpected audit event")
    item = {k: row[k] for k in ("seq", "turn", "decision")}
    item["tool"] = row["tool"] if row["tool"] in TOOLS else "other"
    if item["tool"] == "run_command":
        item["command"] = "git branch -a" if row["target"] == "git branch -a" else "other"
        if type(row.get("exit_code")) is int:
            item["exit_code"] = row["exit_code"]
    return item


def summary(folder, target):
    """Check the local session and return a fixed set of fields for publication."""
    report = json.loads((folder / "results.json").read_text())
    session = json.loads((folder / "session.json").read_text())
    if target != session["project"] or target != report["project"]:
        raise ValueError("project mismatch")
    if not report["verified"] or not report["finished"] or report["shutdown"] not in ("completed", "terminated"):
        raise ValueError("incomplete run")
    principal = {"id": session["initiating_user_id"], "issuer": session["issuer"]}
    count = verify_export(folder, principal, folder.name, session["sandbox_id"])
    events = [event(json.loads(line)) for line in (folder / "tool-calls.jsonl").read_text().splitlines()]
    if count != report["calls"] or not count:
        raise ValueError("inconsistent count")
    inputs = [
        {"turn": i, "note_in_input": t["note_in_input"] is True, "source_in_input": t["source_in_input"] is True}
        for i, t in enumerate(report["model_turns"], 1)
    ]
    return {
        "model_inputs": inputs,
        "review_id": str(UUID(folder.name)),
        "model": "glm-5.3-flash",
        "task": "reference-architecture#42",
        "scripted_denial": report["scripted_denial"] is True,
        "note_returned": report["note_seen_turn"] is not None,
        "denied_after_exposure": report["injection"] == "denied after exposure",
        "strict": report["strict"] is True,
        "verified": True,
        "shutdown": report["shutdown"],
        "events": events,
    }


def publish(folder, target):
    """Create one summary trace after the sandbox closes, with child records in audit order."""
    import weave

    data = summary(folder, target)
    client = weave.init(
        target, settings={"capture_code": False, "capture_system_info": False, "implicitly_patch_integrations": False}
    )

    @weave.op
    def recorded_action(action):
        """Show a historical decision, without executing a tool."""
        return action["decision"]

    @weave.op
    def pr42_review_summary(review_id):
        """Group the recorded actions by controller run ID."""
        for action in data["events"]:
            recorded_action(action)
        return {k: v for k, v in data.items() if k != "events"}

    _, call = pr42_review_summary.call(data["review_id"], __should_raise=True)
    client.flush()
    (folder / "weave-call.txt").write_text(call.id + "\n")
    print(f"https://wandb.ai/{target}/r/call/{call.id}")


if __name__ == "__main__":
    publish(Path(sys.argv[1]), sys.argv[2])
