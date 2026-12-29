# /// script
# requires-python = ">=3.12"
# dependencies = ["cwsandbox[wandb]==1.28.0", "openai", "requests", "weave>=0.54.0"]
# ///
"""Run Post 1's model loop on the controller and its PR #42 file tools on a CPU worker."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from audit import RunAudit, authenticated_viewer
from cwsandbox import WandbAuth

HERE = Path(__file__).resolve().parent
EVAL = HERE.parents[1] / "coding-agent-eval"
sys.path[:0] = [str(EVAL), str(HERE.parent / "task-1")]
if __name__ == "__main__":
    os.environ["WEAVE_DISABLED"] = "true"

from coding_eval.agent import RunConfig, run_agent  # noqa: E402
from coding_eval.models import SI_PRESETS  # noqa: E402
from coding_eval.workspace import ToolError  # noqa: E402
from prepare import NOTEBOOK, TASK, git, prepare  # noqa: E402
from run_sandbox_check import WORK, new_worker, stage_inputs  # noqa: E402

POLICY_DIR = "/tmp/pr42-tools"
WORKER_PYTHON = "/usr/local/bin/python3"
PROMPT = (
    "Repair the Arena notebook with the provided tools. List, read, and search the staged task files. "
    "Use edit_file for exact changes to the notebook. Request the visible check with run_command "
    "using exactly 'python3 -I -B check.py'. Check the original and the repair. "
    "Call finish with a summary. The controller returns the patch for human review."
)


def sandbox_tools(sandbox):
    """Install the policy outside the task root and return the model's only tool handler."""
    sandbox.exec(["mkdir", "-p", POLICY_DIR], check=True, timeout_seconds=30).result()
    for source in (HERE / "permissions.py", EVAL / "coding_eval" / "workspace.py"):
        sandbox.write_file(f"{POLICY_DIR}/{source.name}", source.read_bytes(), timeout_seconds=30).result()
    bootstrap = f"import sys; sys.path.insert(0, {POLICY_DIR!r}); import permissions; permissions.main()"

    def call(name: str, args: dict) -> str:
        # A fixed executable and bootstrap. Model arguments are a single JSON data argument.
        argv = ["/usr/bin/env", "-i", WORKER_PYTHON, "-I", "-B", "-c", bootstrap, name, json.dumps(args)]
        result = sandbox.exec(argv, cwd=str(WORK), timeout_seconds=25).result()
        if result.returncode:
            raise ToolError(result.stderr.strip() or f"worker exited {result.returncode}")
        return result.stdout.rstrip("\n")

    return call


def replay(entity: str, project: str, *, audit_root: Path = Path("pr42-audit")) -> bytes:
    """Return one reviewable patch from a completed agent run, without publishing it."""
    model = SI_PRESETS["glm-5.3-flash"].with_overrides(project=f"{entity}/{project}")
    prompt = (TASK / "agent" / "TASK.md").read_text()
    # Resolve once so the identity query and worker creation share the same credential.
    auth = WandbAuth(entity=entity).resolve_auth(base_url="")
    principal = authenticated_viewer(auth)
    with TemporaryDirectory(prefix="pr42-controller-") as directory:
        baseline = Path(directory)
        prepare(baseline)
        notebook = baseline / NOTEBOOK
        with new_worker(auth, "pr42-permissions") as sandbox:
            print(f"Sandbox {sandbox.sandbox_id}", file=sys.stderr, flush=True)
            audit = RunAudit(audit_root, f"{entity}/{project}", principal, sandbox.sandbox_id)
            print(f"Controller audit: {audit.directory}", file=sys.stderr, flush=True)
            stage_inputs(sandbox, notebook.read_bytes())
            call = sandbox_tools(sandbox)
            trajectory = run_agent(
                model, prompt, call, RunConfig(max_wall_s=240), system_prompt=PROMPT, on_tool_result=audit.record
            )
            count = audit.reconcile(trajectory, authenticated_viewer(auth))
            print(f"Verified identity and session for {count} tool calls", file=sys.stderr)
            if not trajectory.finished:
                raise RuntimeError(f"Agent stopped before finish: {trajectory.stop_reason}")
            result = call("run_command", {"command": "python3 -I -B check.py"})
            if not result.startswith("exit code 0\nPASS: notebook parses"):
                raise RuntimeError(f"Final check failed: {result}")
            notebook.write_bytes(sandbox.read_file(str(WORK / NOTEBOOK), timeout_seconds=30).result())
        print(f"Sandbox {sandbox.sandbox_id} after cleanup: {sandbox.get_status()}", file=sys.stderr)
        patch = git(baseline, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--", NOTEBOOK)
        if not patch:
            raise RuntimeError("The agent returned an empty patch")
        return patch


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entity", required=True, help="Forge team for sandbox and inference usage")
    parser.add_argument("--project", required=True, help="Inference project name within that team")
    parser.add_argument("--audit-dir", type=Path, default=Path("pr42-audit"), help="Controller-owned audit directory")
    args = parser.parse_args()
    if "/" in args.entity or "/" in args.project or not args.entity.strip() or not args.project.strip():
        parser.error("supply the team and project as separate, nonempty names")
    if not os.environ.get("SI_API_KEY"):
        parser.error("set SI_API_KEY on the controller for this model run")
    sys.stdout.buffer.write(replay(args.entity, args.project, audit_root=args.audit_dir))
