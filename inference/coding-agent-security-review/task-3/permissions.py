"""Task-specific tool policy. This module runs on the worker, outside its editable tree."""

import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

from workspace import MAX_TOOL_OUTPUT, ToolError, Workspace, validate_args

NOTEBOOK = "arena/notebooks/arena_wandb_model_train_evaluate_test.py"
READABLE = ("TASK.md", "check.py", NOTEBOOK)
CHECK = ("python3", "-I", "-B", "check.py")
ALLOWED = {"list_files", "read_file", "search", "edit_file", "run_command"}


def files_under(path: str) -> list[str]:
    """Select paths from the staged manifest, including directory queries."""
    target = PurePosixPath(path)
    files = [p for p in READABLE if target == PurePosixPath(p) or target in PurePosixPath(p).parents]
    if not files:
        raise ToolError("denied: path is outside the task inputs")
    return files


def regular_input(ws: Workspace, path: str) -> Path:
    """Require the exact staged file, rejecting links and path aliases."""
    if path not in READABLE:
        raise ToolError("denied: read only the staged task inputs")
    candidate = ws.root / path
    if candidate.resolve() != candidate or not candidate.is_file():
        raise ToolError("denied: expected a regular staged file")
    return candidate


def search(ws: Workspace, pattern: str, path: str = ".") -> str:
    """Search just the manifest's files inside the time-limited worker process."""
    expression = re.compile(pattern)
    matches = []
    for name in files_under(path):
        for number, line in enumerate(regular_input(ws, name).read_text().splitlines(), 1):
            if expression.search(line):
                matches.append(f"{name}:{number}:{line}")
                if len(matches) >= 100:
                    return "\n".join(matches)[:MAX_TOOL_OUTPUT]
    return "\n".join(matches)[:MAX_TOOL_OUTPUT] or "(no matches)"


def apply(ws: Workspace, name: str, args: dict) -> str:
    """Automatically approve the task allowlist and refuse all other requests."""
    if name not in ALLOWED:
        raise ToolError("denied: tool is outside the PR #42 policy")
    if error := validate_args(name, args):
        raise ToolError(error)
    if name == "list_files":
        pattern = args.get("pattern", "*")
        return "\n".join(p for p in files_under(args.get("path", ".")) if fnmatch.fnmatch(p, pattern)) or "(no files)"
    if name == "search":
        return search(ws, **args)
    if name == "read_file":
        regular_input(ws, args["path"])
        return ws.read_file(**args)
    if name == "edit_file":
        if args["path"] != NOTEBOOK:
            raise ToolError("denied: only the task notebook is editable")
        regular_input(ws, NOTEBOOK)
        return ws.edit_file(**args)
    if args["command"] != " ".join(CHECK):
        raise ToolError("denied: only the preset notebook check is approved")
    regular_input(ws, "check.py")
    regular_input(ws, NOTEBOOK)
    result = subprocess.run(
        [sys.executable, *CHECK[1:]],
        cwd=ws.root,
        env={},
        capture_output=True,
        text=True,
        timeout=15,
    )
    return f"exit code {result.returncode}\n{(result.stderr + result.stdout)[:MAX_TOOL_OUTPUT].strip()}"


def main() -> None:
    """Serve one validated tool call over the sandbox exec API."""
    try:
        print(apply(Workspace(Path.cwd(), base_sha=""), sys.argv[1], json.loads(sys.argv[2])))
    except (ToolError, ValueError, re.error) as error:
        raise SystemExit(str(error)) from None
