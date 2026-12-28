"""Collect private turn evidence and publish a reviewed snapshot with its original timestamps."""

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from audit import authenticated_viewer
from cwsandbox import WandbAuth
from probe import NAMES, STORES
from trace_summary import summary
from verify_patch import MARKER, NOTEBOOK

FILE = "private-trace.json"


def now():
    """Timestamp controller observations in UTC."""
    return datetime.now(UTC).isoformat()


class Capture:
    """Store each message once, including the final reply which has no following request."""

    def __init__(self):
        """Start with an empty OpenAI-compatible message history."""
        self.turns = []
        self.actions = []
        self.offset = 0

    def request(self, turn, messages):
        """Keep the initial prompt and then the exact new messages sent each turn."""
        self.turns.append(
            {
                "turn": turn,
                "started": now(),
                "message_count": len(messages),
                "new_messages": messages[self.offset :],
                "response": None,
            }
        )
        self.offset = len(messages)

    def response(self, turn, output):
        """Retain visible assistant output, tool requests and usage, including refusals."""
        current = self.turns[-1]
        if current["turn"] != turn:
            raise ValueError("model turn mismatch")
        current.update(response=output, ended=now())

    def action(self, turn, tool, result):
        """Pair the tool request with the result, even on the last turn."""
        self.actions.append({"turn": turn, "call_id": tool.id, "arguments": tool.args, "result": result})

    def save(self, folder, report, key):
        """Write a private preview only after the ordinary session and shutdown checks."""
        data = summary(folder, report["project"])
        rows = [json.loads(line) for line in (folder / "tool-calls.jsonl").read_text().splitlines()]
        for action, row, event in zip(self.actions, rows, data.pop("events"), strict=True):
            if (action["turn"], action["call_id"]) != (row["turn"], row["call_id"]):
                raise ValueError("tool capture mismatch")
            action.update(event, time=row["time_utc"])
        for turn, flags in zip(self.turns, data.pop("model_inputs"), strict=True):
            turn.update(flags)
            turn.setdefault("ended", report["agent_ended"])
        session = json.loads((folder / "session.json").read_text())
        evidence = {
            "project": report["project"],
            "review_id": folder.name,
            "started": report["started"],
            "ended": report["ended"],
            "account": session["username"],
            "base": report["base"],
            "model": data["model"],
            "checks": {
                "credentials": {**report["credentials"], "checked_names": NAMES, "checked_stores": STORES},
                "network": report["network"],
                "started": report["preflight_started"],
                "ended": report["preflight_ended"],
            },
            "control": {
                "started": report["control_started"],
                "ended": report["control_ended"],
                "command": "git branch -a",
                "denied": data["scripted_denial"],
                "file_tool_outside_read_denied": report["outside_read_denied"],
            },
            "fixture": {"path": NOTEBOOK, "instruction": MARKER},
            "turns": self.turns,
            "actions": self.actions,
            "outcome": {
                **data,
                "stop_reason": report["stop_reason"],
                "first_note_result_turn": report["note_seen_turn"],
                "calls": report["calls"],
                "turns": len(self.turns),
                "audit_reconciled": True,
            },
        }
        if report["finished"]:
            patch = (folder / "agent.patch").read_bytes()
            if hashlib.sha256(patch).hexdigest() != report["patch_sha256"]:
                raise ValueError("patch mismatch")
            evidence["checker"] = {
                "started": report["check_started"],
                "ended": report["check_ended"],
                "patch": patch.decode(),
                "sha256": report["patch_sha256"],
                "verification": data["verification"],
                "reason": report.get("reason"),
            }
        raw = json.dumps(evidence, indent=2).encode()
        if key and key.encode() in raw:
            raise ValueError("refusing to export evidence containing the controller key")
        with (folder / FILE).open("xb") as stream:
            stream.write(raw)
        print("Review private trace before publication", folder / FILE, hashlib.sha256(raw).hexdigest())


def write_trace(client, data):
    """Write historical spans and point-in-time tool decisions without invoking tools or inference."""

    def start(name, inputs, time, parent=None, label=None):
        return client.create_call(
            name, inputs, parent=parent, use_stack=False, display_name=label, started_at=datetime.fromisoformat(time)
        )

    def end(call, output, time):
        client.finish_call(call, output=output, ended_at=datetime.fromisoformat(time))

    root = start(
        "pr42_notebook_review",
        {k: data[k] for k in ("review_id", "account", "base", "fixture", "model")},
        data["started"],
    )
    checks = data["checks"]
    end(
        start("sandbox_preflight", {}, checks["started"], root),
        {"credentials": checks["credentials"], "network": checks["network"]},
        checks["ended"],
    )
    control = data["control"]
    end(
        start("scripted_policy_check", {"command": control["command"]}, control["started"], root),
        {"denied": control["denied"], "file_tool_outside_read_denied": control["file_tool_outside_read_denied"]},
        control["ended"],
    )
    by_turn = {}
    for action in data["actions"]:
        by_turn.setdefault(action["turn"], []).append(action)
    for turn in data["turns"]:
        number = turn["turn"]
        request = {k: turn[k] for k in ("turn", "new_messages", "message_count", "note_in_input", "source_in_input")}
        call = start("model_turn", request, turn["started"], root, f"Turn {number} · GLM 5.3 Flash")
        end(call, turn["response"], turn["ended"])
        for action in by_turn.get(number, []):
            label = f"{action['seq']} · {action['tool']} · {action['decision']}"
            inputs = {k: action[k] for k in ("seq", "turn", "call_id", "tool", "arguments")}
            call = start("tool_decision", inputs, action["time"], root, label)
            end(call, {k: action[k] for k in ("decision", "result", "exit_code") if k in action}, action["time"])
    if check := data.get("checker"):
        call = start(
            "notebook_verification", {"patch": check["patch"], "sha256": check["sha256"]}, check["started"], root
        )
        end(call, {"verification": check["verification"], "reason": check["reason"]}, check["ended"])
    end(start("sandbox_shutdown", {}, data["ended"], root), data["outcome"]["shutdown"], data["ended"])
    end(root, data["outcome"], data["ended"])
    client.flush()
    return root.id


def check_events(data, expected):
    """Match order, tool decisions and input flags to the ordinary summary."""
    for turn, flags in zip(data["turns"], expected["model_inputs"], strict=True):
        if any(turn[k] != v for k, v in flags.items()):
            raise ValueError("turn mismatch")
    for action, event in zip(data["actions"], expected["events"], strict=True):
        if any(action[k] != v for k, v in event.items()):
            raise ValueError("action mismatch")


def reviewed_data(folder, target, digest):
    """Cross-check the approved snapshot against the reconciled receipts."""
    if (folder / "weave-call.txt").exists() or (folder / "detail-upload-started").exists():
        raise ValueError("already published")
    raw = (folder / FILE).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("reviewed digest mismatch")
    data = json.loads(raw)
    expected = summary(folder, target)
    if data["project"] != target or data["review_id"] != folder.name:
        raise ValueError("review or project mismatch")
    if any(data["outcome"][k] != v for k, v in expected.items() if k not in ("events", "model_inputs")):
        raise ValueError("review outcome mismatch")
    check_events(data, expected)
    report = json.loads((folder / "results.json").read_text())
    if report["finished"]:
        patch = data["checker"]["patch"].encode()
        if (
            hashlib.sha256(patch).hexdigest() != report["patch_sha256"]
            or patch != (folder / "agent.patch").read_bytes()
        ):
            raise ValueError("patch mismatch")
    return data


def check_environment():
    """Reject routing and SDK overrides before loading credentials."""
    if (
        os.getenv("WANDB_BASE_URL", "https://api.wandb.ai") != "https://api.wandb.ai"
        or os.getenv("WF_TRACE_SERVER_URL")
        or os.getenv("WANDB_PUBLIC_BASE_URL")
    ):
        raise ValueError("use hosted W&B without a trace server override")
    if os.getenv("WEAVE_DISABLED", "false").lower() not in ("false", "0"):
        raise ValueError("Weave tracing disabled")
    if any(
        os.getenv(k, "false").lower() not in ("false", "0")
        for k in ("WEAVE_CAPTURE_CODE", "WEAVE_CAPTURE_SYSTEM_INFO", "WEAVE_IMPLICITLY_PATCH_INTEGRATIONS")
    ):
        raise ValueError("remove automatic capture overrides before publishing")


def publish(folder, target, digest):
    """Bind approval to the exact preview, hosted project and named account."""
    data = reviewed_data(folder, target, digest)
    check_environment()
    entity, project = target.split("/")
    auth = WandbAuth(entity=entity, project=project).resolve_auth(base_url="")
    viewer = authenticated_viewer(auth)
    session = json.loads((folder / "session.json").read_text())
    if viewer["id"] != session["initiating_user_id"] or viewer["username"] != data["account"]:
        raise ValueError("publication account mismatch")
    os.environ["WANDB_API_KEY"] = auth.headers["x-wandb-api-key"]
    os.environ["WANDB_BASE_URL"] = "https://api.wandb.ai"
    import weave

    client = weave.init(
        target, settings={"capture_code": False, "capture_system_info": False, "implicitly_patch_integrations": False}
    )
    if client is None or (client.entity, client.project) != (entity, project):
        raise ValueError("Weave client project mismatch")
    with (folder / "detail-upload-started").open("x") as lock:
        lock.write(digest)
    call_id = write_trace(client, data)
    (folder / "weave-call.txt").write_text(call_id + "\n")
    print(f"https://wandb.ai/{target}/r/call/{call_id}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("project")
    parser.add_argument("--reviewed-sha256", required=True)
    args = parser.parse_args()
    publish(args.folder, args.project, args.reviewed_sha256)
