from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import weave
from weave.trace.context.call_context import tracing_disabled

from runner_settings import (DATA_DIR, approved_repo, check_mirror, check_task, https_url,
                             private_file, read_json)

from coding_eval import PRESETS, ModelSpec, build_tasks
from coding_eval.evaluate import CodingAgentModel
from coding_eval.isolated_workspace import check_worker_image
from coding_eval.tasks import DEFAULT_CACHE_DIR, repo_cache_dir


DEFAULT_RUN_TASK = DATA_DIR / "smoke_tasks.json"
DEFAULT_PREPARE_TASK = DATA_DIR / "smoke_tasks.json"
RESULTS_DIR = DATA_DIR / "smoke_results"
SUMMARY_FIELDS = (
    "attempt_id", "finished", "stop_reason", "turns", "tool_calls_executed",
    "diff_lines", "input_tokens", "cached_input_tokens", "output_tokens",
    "ttft_s", "wall_s",
)
REQUIRED_TASK_FIELDS = ("task_id", "prompt", "repo", "base_sha")


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Set {name} in this terminal first.")
    return value


def write_json(path: Path, value: object) -> None:
    with private_file(path) as file:
        json.dump(value, file, indent=2)
        file.write("\n")


def validate_task(task: object) -> dict:
    if not isinstance(task, dict):
        raise SystemExit("Expected a task object in the JSON file.")
    missing = [key for key in REQUIRED_TASK_FIELDS if not task.get(key)]
    if missing:
        raise SystemExit(f"Task is missing required fields: {', '.join(missing)}")
    if any(not isinstance(task[k], str) for k in REQUIRED_TASK_FIELDS):
        raise ValueError("Task identifiers, repository, revision and prompt must be strings.")
    fields = (*REQUIRED_TASK_FIELDS, "mode", "category", "lines_added", "lines_removed")
    result = {key: task[key] for key in fields if key in task}
    result["file_count"] = task.get("file_count", len(task.get("reference_files") or []))
    return result


def prepare(repo: str, task_file: Path) -> None:
    if task_file.exists():
        raise SystemExit(f"{task_file} already exists. Reuse it or choose another path.")
    tasks = build_tasks(
        repo, n_tasks=1, n_plan_tasks=0, max_lines=25, max_files=1, scan_limit=500,
    )
    if not tasks:
        raise SystemExit("No small edit found. Try another approved repository.")
    task = dict(tasks[0])
    task.setdefault("repo", repo)
    write_json(task_file, [validate_task(task)])
    print(f"Saved task {task['task_id']} to {task_file}")


def endpoint_spec(endpoint: str) -> ModelSpec:
    preset = PRESETS["deepseek-v4-pro"]
    if endpoint == "si":
        spec = preset.with_overrides(
            label="deepseek-pro-si",
            project=required_env("SI_PROJECT"),
            input_price=None,
            cached_input_price=None,
            output_price=None,
        )
        if not spec.api_key():
            raise SystemExit("Set SI_API_KEY or WANDB_API_KEY first.")
        return spec

    required_env("DI_API_KEY")
    return ModelSpec(
        label="deepseek-pro-di",
        model=required_env("DI_MODEL"),
        base_url=https_url(required_env("DI_BASE_URL"), gateway=True),
        api_key_env="DI_API_KEY",
        max_output_tokens=preset.max_output_tokens,
        extra_body=dict(preset.extra_body),
    )


def predict_attempt(model, trace: bool, **task):
    if trace:
        return CodingAgentModel.predict.call(model, **task)
    with tracing_disabled():
        return model.predict(**task), None


def run(endpoint: str, run_id: str, task_file: Path, max_turns: int, repo: str, trace: bool) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise SystemExit("--run-id can contain only letters, numbers, hyphens, and underscores.")
    if not task_file.is_file():
        raise SystemExit(f"Task file not found: {task_file}")
    _, tasks = read_json(task_file)
    if not isinstance(tasks, list) or len(tasks) != 1:
        raise SystemExit("The smoke task file must contain exactly one task in a JSON list.")
    task = validate_task(tasks[0])
    check_task(task, repo)
    check_mirror(repo, repo_cache_dir(repo, DEFAULT_CACHE_DIR), {task["base_sha"]})
    check_worker_image()
    spec = endpoint_spec(endpoint)
    print(f"Inference endpoint: {spec.base_url}", flush=True)
    if trace:
        required_env("WANDB_API_KEY")
        project = required_env("WEAVE_PROJECT")
        print(f"Weave {project} receives prompts, repository paths, tool output and diffs.", flush=True)
    output_path = RESULTS_DIR / f"{run_id}-{endpoint}.json"
    if output_path.exists():
        raise SystemExit(f"{output_path} already exists. Choose a new run ID.")

    tags = {
        "endpoint": endpoint,
        "run_id": run_id,
        "arrival_id": "smoke-001",
        "task_id": task["task_id"],
        "phase": "smoke",
    }

    if trace:
        weave.init(project)
    try:
        model = CodingAgentModel(
            label=spec.label,
            spec=spec.to_dict(),
            suite=run_id,
            profile="strict",
            max_turns=max_turns,
            stream=True,
            allow_any_command=False, isolate_tools=True,
        )

        with weave.attributes(tags):
            # Op.call() needs the instance explicitly for this decorated method.
            result, call = predict_attempt(
                model, trace,
                task_id=task["task_id"],
                prompt=task["prompt"],
                repo=task["repo"],
                base_sha=task["base_sha"],
                mode=task.get("mode") or "edit",
                category=task.get("category"),
            )

        summary = {
            **tags,
            "weave_call_id": call.id if call is not None else None,
            **{key: result.get(key) for key in SUMMARY_FIELDS},
        }
        write_json(output_path, summary)
        print(json.dumps(summary, indent=2))
        print(f"Saved: {output_path}")

        if call is not None:
            # A labeling issue should not discard a completed model attempt.
            try:
                call.feedback.add_note(f"Endpoint: {endpoint.upper()}")
            except Exception as exc:
                print(f"Weave Feedback note failed: {type(exc).__name__}", file=sys.stderr)
            try:
                call.set_display_name(f"[{endpoint.upper()}] {task['task_id']}")
            except Exception as exc:
                print(f"Weave display name update failed: {type(exc).__name__}", file=sys.stderr)

        if result.get("stop_reason") in {"setup_error", "api_error"}:
            raise SystemExit("Attempt failed. See the stop reason in the saved summary.")
    finally:
        if trace:
            weave.finish()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one ungraded DeepSeek coding task.")
    commands = parser.add_subparsers(dest="command", required=True)

    prep = commands.add_parser("prepare")
    prep.add_argument("--repo", type=approved_repo, required=True, help="Approved repo URL or local path")
    prep.add_argument("--task-file", type=Path, default=DEFAULT_PREPARE_TASK)

    attempt = commands.add_parser("run")
    attempt.add_argument("--repo", type=approved_repo, required=True)
    attempt.add_argument("--trace", action="store_true", help="Send prompts, tool outputs and diffs to WEAVE_PROJECT")
    attempt.add_argument("--endpoint", choices=("si", "di"), required=True)
    attempt.add_argument("--run-id", required=True)
    attempt.add_argument("--task-file", type=Path, default=DEFAULT_RUN_TASK)
    attempt.add_argument("--max-turns", type=int, default=12)

    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.repo, args.task_file)
    else:
        if not 1 <= args.max_turns <= 50:
            parser.error("--max-turns must be between 1 and 50")
        run(args.endpoint, args.run_id, args.task_file, args.max_turns, args.repo, args.trace)


if __name__ == "__main__":
    main()
