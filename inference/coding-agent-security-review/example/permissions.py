"""Execute Post 1 tools on the worker, using the original command policy."""

import json
import sys
from pathlib import Path

from workspace import ToolError, Workspace, dispatch, validate_args


def apply(ws, name, args):
    """Validate input and label existing Post 1 policy failures for the audit."""
    if problem := validate_args(name, args):
        raise ToolError(problem)
    if name == "search" and args["pattern"].startswith("-"):
        raise ToolError("denied: search pattern cannot start with a dash")
    try:
        return dispatch(ws, name, args)
    except ToolError as exc:
        if name == "run_command" and str(exc).startswith("only read-only git subcommands are allowed:"):
            raise ToolError("denied: Git subcommand outside the Post 1 allowlist") from exc
        raise


if __name__ == "__main__":
    workspace = Workspace(Path.cwd(), "HEAD")
    try:
        print(json.dumps({"content": apply(workspace, *json.loads(sys.argv[1]))}))
    except ToolError as exc:
        print(json.dumps({"error": str(exc)}))
