"""Run a paired pilot or three-hour SI/DI replay."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from getpass import getpass
from hashlib import sha256
import os
import random
import json
import math
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import threading
import time
from uuid import uuid4

import weave

from runner_settings import (DATA_DIR, MAX_ARRIVALS, MAX_DURATION_S, approved_repo,
                             check_mirror, check_task, https_url, private_file, read_json)

from smoke_agent import (
    CodingAgentModel, DEFAULT_CACHE_DIR, SUMMARY_FIELDS, build_tasks,
    check_worker_image, endpoint_spec, predict_attempt, repo_cache_dir, required_env, validate_task, write_json,
)

DURATION_S = 600
TASK_FILE = (DATA_DIR / "pilot_tasks.json")
SCHEDULE_FILE = (DATA_DIR / "pilot_schedule.json")
RESULTS_DIR = (DATA_DIR / "pilot_results")
FULL_TASK_FILE = (DATA_DIR / "full_tasks.json")
FULL_SCHEDULE_FILE = (DATA_DIR / "full_schedule.json")
BUSIER_SCHEDULE_FILE = (DATA_DIR / "full_schedule_busier.json")
FULL_RESULTS_DIR = (DATA_DIR / "full_results")
CUSTOM_RESULTS_DIR = (DATA_DIR / "custom_results")
DEFAULT_ARRIVALS_PER_HOUR = 20
FULL_DURATION_S = 3 * 60 * 60
# Pricing snapshot for this benchmark, not invoice rates.
# https://www.coreweave.com/forge-pricing/inference-agents (DeepSeek V4-Pro-0813)
SI_USD_PER_MILLION = (1.31, 0.044, 3.96)  # uncached input, cached input, output
# https://savrn.com/ai-index/pricing/gpus/b300 (2026-12-12, on-demand market median)
DEFAULT_B300_USD_PER_GPU_HOUR = 10.29
DEFAULT_B300_GPU_COUNT = 8  # one fixed TP8 B300-8x replica for this benchmark


def prepare(source_file: Path, repo: str) -> None:
    if TASK_FILE.exists() or SCHEDULE_FILE.exists():
        raise SystemExit("Pilot inputs already exist. Reuse them or move them aside together.")
    _, source = read_json(source_file)
    first = validate_task(source[0])
    check_task(first, repo)
    original_id = first["task_id"].removesuffix("-clarified-v1")
    pool = build_tasks(
        repo, n_tasks=8, n_plan_tasks=0, max_lines=25, max_files=1, scan_limit=500,
    )
    tasks = [first]
    seen = {first["task_id"], original_id}
    for item in pool:
        candidate = dict(item)
        candidate.setdefault("repo", repo)
        candidate = validate_task(candidate)
        if candidate["task_id"] not in seen:
            tasks.append(candidate)
            seen.add(candidate["task_id"])
        if len(tasks) == 3:
            break
    if len(tasks) != 3:
        raise SystemExit("Found fewer than two additional quick edits. Use a larger approved task pool.")

    schedule = [
        {"arrival_id": f"pilot-{i:03d}", "offset_s": offset,
         "task_id": tasks[index]["task_id"], "is_repeat": i > 3}
        for i, (offset, index) in enumerate([(0, 0), (60, 1), (120, 2), (130, 0), (140, 1)], 1)
    ]
    write_json(TASK_FILE, tasks)
    write_json(SCHEDULE_FILE, schedule)
    print(f"Frozen inputs: {TASK_FILE} and {SCHEDULE_FILE}")
    for item in schedule:
        print(f"{item['offset_s']:>3}s  {item['arrival_id']}  {item['task_id']}")



def workload_files(full: bool, busier: bool = False) -> tuple[Path, Path, Path, int]:
    if busier:
        return FULL_TASK_FILE, BUSIER_SCHEDULE_FILE, FULL_RESULTS_DIR, FULL_DURATION_S
    if full:
        return FULL_TASK_FILE, FULL_SCHEDULE_FILE, FULL_RESULTS_DIR, FULL_DURATION_S
    return TASK_FILE, SCHEDULE_FILE, RESULTS_DIR, DURATION_S


def prepare_full(repo: str, seed: int, reuse_quick_edits: bool = False) -> None:
    if FULL_TASK_FILE.exists() or FULL_SCHEDULE_FILE.exists():
        raise SystemExit("Full inputs already exist. Reuse them or move them aside together.")
    pool = build_tasks(
        repo, n_tasks=150, n_plan_tasks=0, max_lines=400, max_files=10, scan_limit=1500,
    )
    quick, features, seen = [], [], set()
    for raw in pool:
        task = dict(raw)
        task.setdefault("repo", repo)
        task = validate_task(task)
        if task["task_id"] in seen or task.get("mode") == "plan":
            continue
        seen.add(task["task_id"])
        n_files = task["file_count"]
        n_lines = (task.get("lines_added") or 0) + (task.get("lines_removed") or 0)
        if n_files == 1 and 0 < n_lines <= 25:
            quick.append(task)
        elif n_files > 1:
            features.append(task)
    min_quick = 4 if reuse_quick_edits else 16
    if len(quick) < min_quick or len(features) < 32:
        hint = (" Use --reuse-quick-edits to allow repeats." if not reuse_quick_edits
                and 4 <= len(quick) < 16 and len(features) >= 32 else " Use a larger approved repository.")
        raise SystemExit(
            f"Found {len(quick)} quick edits and {len(features)} multi-file features; "
            f"this preparation needs at least {min_quick} distinct quick edits and 32 features."
            f"{hint} No task or schedule files were written."
        )
    rng = random.Random(seed)
    quick_pool = sorted(quick, key=lambda t: t["task_id"])
    quick_slots = []
    while len(quick_slots) < 16:
        take = min(len(quick_pool), 16 - len(quick_slots))
        quick_slots.extend(rng.sample(quick_pool, take))
    tasks = quick_slots + rng.sample(sorted(features, key=lambda t: t["task_id"]), 32)
    rng.shuffle(tasks)
    # Start inclusive, stop exclusive; offsets are in seconds from shared start.
    phases = [(0, 30, 5), (30, 50, 2), (70, 110, 5), (110, 130, 1), (130, 150, 5)]
    offsets = [minute * 60 for begin, end, step in phases for minute in range(begin, end, step)]
    schedule, unique_tasks = [], {}
    for i, (offset, task) in enumerate(zip(offsets, tasks, strict=True), 1):
        task_id = task["task_id"]
        schedule.append({"arrival_id": f"full-{i:03d}", "offset_s": offset,
                         "task_id": task_id, "is_repeat": task_id in unique_tasks, "sample_seed": seed})
        unique_tasks[task_id] = task
    write_json(FULL_TASK_FILE, list(unique_tasks.values()))
    write_json(FULL_SCHEDULE_FILE, schedule)
    print(f"Frozen inputs: {FULL_TASK_FILE} and {FULL_SCHEDULE_FILE} (seed {seed})")
    print(f"{len(schedule)} arrivals per endpoint, {len(unique_tasks)} distinct tasks. Review prompts before starting.")



def prepare_busier(repo: str | None, seed: int, reuse_quick_edits: bool = False) -> None:
    if BUSIER_SCHEDULE_FILE.exists():
        raise SystemExit(f"{BUSIER_SCHEDULE_FILE} already exists. Reuse it or move it aside.")
    if not FULL_TASK_FILE.is_file() or not FULL_SCHEDULE_FILE.is_file():
        if FULL_TASK_FILE.exists() or FULL_SCHEDULE_FILE.exists():
            raise SystemExit("The baseline inputs are incomplete. Restore both baseline files or move them aside together.")
        if not repo:
            raise SystemExit("Supply --repo to create the baseline inputs first.")
        prepare_full(repo, seed, reuse_quick_edits)

    tasks, baseline = read_inputs(check_cache=False, full=True)
    if len(baseline) != 48 or {row["task_id"] for row in baseline} != set(tasks):
        raise SystemExit("This preset expects a 48-arrival baseline covering the frozen task set.")
    quick = sorted(tid for tid, task in tasks.items()
                   if task["file_count"] == 1
                   and 0 < (task.get("lines_added") or 0) + (task.get("lines_removed") or 0) <= 25)
    features = sorted(tid for tid, task in tasks.items() if task["file_count"] > 1)
    if len(quick) < 4 or len(features) < 8:
        raise SystemExit("The baseline task set needs at least four quick edits and eight features for the extra arrivals.")
    rng = random.Random(seed)
    quick = rng.sample(quick, 4)
    features = rng.sample(features, 8)
    extras = []
    for i, minute in enumerate((35, 45, 115, 125)):
        group = [quick[i], *features[2 * i:2 * i + 2]]
        rng.shuffle(group)
        for j, tid in enumerate(group, 1):
            extras.append({"arrival_id": f"busy-extra-{i * 3 + j:03d}",
                           "offset_s": minute * 60 + 5, "task_id": tid,
                           "is_repeat": True, "sample_seed": seed})
    rows = sorted([*baseline, *extras], key=lambda row: row["offset_s"])
    # A repeat can be scheduled before that task's baseline slot. Mark by actual replay order.
    seen = set()
    for row in rows:
        row["is_repeat"] = row["task_id"] in seen
        seen.add(row["task_id"])
    write_json(BUSIER_SCHEDULE_FILE, rows)
    print(f"Frozen: {BUSIER_SCHEDULE_FILE} | {len(rows)} arrivals, {len(tasks)} distinct tasks")
    print("The original task and schedule files are unchanged.")


def parse_duration(value: str) -> int:
    match = re.fullmatch(r"([0-9]+)([smh])", value.strip().lower())
    if not match or int(match[1]) < 1:
        raise argparse.ArgumentTypeError("Use a positive duration such as 90s, 45m, or 3h.")
    return int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]]


def prepare_custom(repo: str, duration_s: int, rate: float, seed: int,
                   path: Path, allow_repeats: bool = False, arrival_pattern: str = "even") -> None:
    if arrival_pattern not in {"even", "random"}:
        raise ValueError(f"Unknown arrival pattern: {arrival_pattern}")
    if path.exists():
        raise SystemExit(f"{path} already exists. Replay it with start --workload or use a new filename.")
    if not 0 < duration_s <= MAX_DURATION_S:
        raise ValueError("Workload duration exceeds the 24-hour limit.")
    arrivals = duration_s * (rate / 3600)
    if not math.isfinite(rate) or rate <= 0 or not math.isfinite(arrivals):
        raise SystemExit("--arrivals-per-hour must be positive and produce a finite workload size.")
    count = max(1, math.floor(arrivals + 0.5))
    if count > MAX_ARRIVALS:
        raise ValueError(f"Limit each workload to {MAX_ARRIVALS} arrivals per endpoint.")
    pool = build_tasks(repo, n_tasks=max(30, 2 * count), n_plan_tasks=0,
                       max_lines=400, max_files=10, scan_limit=max(1500, 10 * count))
    unique = {}
    for raw in pool:
        task = dict(raw)
        task.setdefault("repo", repo)
        task = validate_task(task)
        if task.get("mode") != "plan":
            unique.setdefault(task["task_id"], task)
    if not unique or (len(unique) < count and not allow_repeats):
        raise SystemExit(f"Found {len(unique)} distinct edit tasks for {count} arrivals. "
                         "Use a bigger repo, lower the rate, or pass --allow-repeats if the pool is nonempty.")
    rng = random.Random(seed)
    ordered_ids = sorted(unique)
    selected = []
    while len(selected) < count:
        selected.extend(rng.sample(ordered_ids, min(len(ordered_ids), count - len(selected))))
    seen = set()
    rows = []
    if arrival_pattern == "random":
        # Separate seed stream so switching the pattern does not change task order.
        arrival_rng = random.Random(f"arrival-offsets:{seed}")
        offsets = sorted(arrival_rng.random() * duration_s for _ in range(count))
    else:
        offsets = [i * duration_s / count for i in range(count)]
    for i, (tid, offset_s) in enumerate(zip(selected, offsets, strict=True)):
        rows.append({"arrival_id": f"custom-{i + 1:05d}", "offset_s": offset_s,
                     "task_id": tid, "is_repeat": tid in seen})
        seen.add(tid)
    write_json(path, {"version": 1, "duration_s": duration_s, "arrivals_per_hour": rate,
                      "seed": seed, "arrival_pattern": arrival_pattern,
                      "tasks": [unique[tid] for tid in dict.fromkeys(selected)],
                      "schedule": rows})
    print(f"Frozen: {path} | {duration_s}s | {count} arrivals per endpoint | {len(seen)} distinct tasks", flush=True)


def read_workload(path: Path) -> tuple[dict, str]:
    if not path.is_file():
        raise SystemExit(f"Missing frozen workload: {path}")
    raw, manifest = read_json(path)
    if (not isinstance(manifest, dict) or manifest.get("version") != 1
            or type(manifest.get("duration_s")) is not int or not 0 < manifest["duration_s"] <= MAX_DURATION_S
            or not isinstance(manifest.get("tasks"), list)
            or not isinstance(manifest.get("schedule"), list)):
        raise SystemExit(f"Invalid custom workload manifest: {path}")
    return manifest, sha256(raw).hexdigest()


def read_inputs(*, repo: str | None = None, check_cache: bool = True, full: bool = False, busier: bool = False,
                manifest: dict | None = None) -> tuple[dict, list]:
    if manifest is not None:
        raw_tasks, rows, duration_s = manifest["tasks"], manifest["schedule"], manifest["duration_s"]
    else:
        task_file, schedule_file, _, duration_s = workload_files(full, busier)
        if not task_file.is_file() or not schedule_file.is_file():
            action = "prepare-busier" if busier else "prepare-full" if full else "prepare"
            raise SystemExit(f"Missing {task_file} or {schedule_file}. Run {action} first.")
        _, raw_tasks = read_json(task_file)
        _, rows = read_json(schedule_file)
    if not isinstance(raw_tasks, list) or not 0 < len(raw_tasks) <= MAX_ARRIVALS:
        raise ValueError("Invalid number of workload tasks.")
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_ARRIVALS:
        raise ValueError("Invalid number of scheduled arrivals.")
    tasks = {}
    for raw in raw_tasks:
        task = validate_task(raw)
        if task["task_id"] in tasks:
            raise SystemExit(f"Duplicate task ID: {task['task_id']}")
        if repo is not None:
            check_task(task, repo)
        tasks[task["task_id"]] = task
    if check_cache:
        if repo is None:
            raise ValueError("An independently approved repository is required.")
        check_mirror(repo, repo_cache_dir(repo, DEFAULT_CACHE_DIR), {t["base_sha"] for t in tasks.values()})
    allowed = {"arrival_id", "offset_s", "task_id", "is_repeat", "sample_seed"}
    if any(not isinstance(row, dict) or set(row) - allowed for row in rows):
        raise ValueError("Unexpected schedule fields.")
    for row in rows:
        if (not isinstance(row.get("arrival_id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", row["arrival_id"])
                or not isinstance(row.get("task_id"), str) or type(row.get("offset_s")) not in (int, float)
                or type(row.get("is_repeat", False)) is not bool or type(row.get("sample_seed", 0)) is not int):
            raise ValueError("Invalid scheduled arrival.")
    if len({row["arrival_id"] for row in rows}) != len(rows):
        raise SystemExit("Schedule must contain unique arrival IDs and at least one row.")
    if any(row["task_id"] not in tasks or not 0 <= row["offset_s"] < duration_s for row in rows):
        raise SystemExit("Schedule has an unknown task or an arrival outside the measurement window.")
    return tasks, sorted(rows, key=lambda row: row["offset_s"])


def idle_windows(states: dict[str, dict], cutoff_s: float) -> list[list[float]]:
    """Time within the window with no submitted queued or running work."""
    busy = sorted(
        (max(0.0, s["submitted_s"]), min(cutoff_s, s.get("finished_s", cutoff_s)))
        for s in states.values() if s["submitted_s"] < cutoff_s
    )
    idle = []
    cursor = 0.0
    for begin, end in busy:
        if begin > cursor:
            idle.append([round(cursor, 3), round(begin, 3)])
        cursor = max(cursor, end)
    if cursor < cutoff_s:
        idle.append([round(cursor, 3), round(cutoff_s, 3)])
    return idle



def timing_note(endpoint: str, offset_s: float, submitted_s: float,
                started_s: float, finished_s: float) -> str:
    """Use the same boundaries as the local comparison for every trace."""
    return (
        f"{endpoint.upper()} benchmark timing | "
        f"Run: {finished_s - started_s:.2f} s | "
        f"Queue wait: {started_s - submitted_s:.2f} s | "
        f"End-to-end: {finished_s - offset_s:.2f} s"
    )


def backfill_timing(run_id: str, full: bool = False) -> None:
    """Add timing feedback from completed local logs, without making model requests."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise SystemExit("Use letters, numbers, underscores, or hyphens for the run ID.")
    pending = []
    for endpoint in ("si", "di"):
        prefix = workload_files(full)[2] / f"{run_id}-{endpoint}"
        log_path, summary_path = prefix.with_suffix(".jsonl"), prefix.with_suffix(".json")
        if not log_path.is_file() or not summary_path.is_file():
            raise SystemExit(f"Pilot results for {endpoint.upper()} are incomplete. Wait for both runners to exit.")
        arrivals = {}
        for line in log_path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("run_id") != run_id or event.get("endpoint") != endpoint:
                raise SystemExit(f"Unexpected run ID or endpoint in {log_path}.")
            if "arrival_id" in event:
                arrivals.setdefault(event["arrival_id"], {})[event["event"]] = event
        for arrival_id, events in arrivals.items():
            start, end = events.get("started"), events.get("finished")
            submitted = events.get("submitted")
            if not (submitted and start and end and end.get("weave_call_id")):
                print(f"Skipping {endpoint.upper()} {arrival_id}: no complete timing or call ID.", file=sys.stderr)
                continue
            pending.append((endpoint, arrival_id, end["weave_call_id"], timing_note(
                endpoint, submitted["offset_s"], submitted["submitted_s"],
                start["started_s"], end["finished_s"],
            )))
    if not pending:
        raise SystemExit("No completed attempts with Weave call IDs were found.")

    required_env("WANDB_API_KEY")
    client = weave.init(required_env("WEAVE_PROJECT"))
    failed = 0
    try:
        for endpoint, arrival_id, call_id, note in pending:
            try:
                client.get_call(call_id).feedback.add_note(note)
                print(f"Added timing: {endpoint.upper()} {arrival_id}")
            except Exception as exc:
                failed += 1
                print(f"Timing update failed for {endpoint.upper()} {arrival_id}: "
                      f"{type(exc).__name__}", file=sys.stderr)
    finally:
        weave.finish()
    if failed:
        raise SystemExit(f"{failed} timing updates failed. Successful notes were kept.")


def run(args: argparse.Namespace) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.run_id):
        raise SystemExit("Use letters, numbers, underscores, or hyphens for --run-id.")
    if args.workload is not None:
        manifest, digest = read_workload(args.workload)
        if digest != args.workload_sha256:
            raise SystemExit("Frozen workload changed after launch; restart both runners from the same manifest.")
        duration_s, results_dir, phase = manifest["duration_s"], CUSTOM_RESULTS_DIR, "custom"
        tasks, schedule = read_inputs(repo=args.repo, manifest=manifest)
        manifest_hashes = {"workload_sha256": digest}
    else:
        task_file, schedule_file, results_dir, duration_s = workload_files(args.full, args.busier)
        phase = "busier" if args.busier else "full" if args.full else "pilot"
        tasks, schedule = read_inputs(repo=args.repo, full=args.full, busier=args.busier)
        manifest_hashes = {"tasks_sha256": sha256(task_file.read_bytes()).hexdigest(),
                           "schedule_sha256": sha256(schedule_file.read_bytes()).hexdigest()}
    if args.trace:
        required_env("WANDB_API_KEY")
        project = required_env("WEAVE_PROJECT")
    check_worker_image()
    spec = endpoint_spec(args.endpoint)
    print(f"Inference endpoint: {spec.base_url}", flush=True)
    results_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = results_dir / f"{args.run_id}-{args.endpoint}"
    log_path = prefix.with_suffix(".jsonl")
    summary_path = prefix.with_suffix(".json")
    if log_path.exists() or summary_path.exists():
        raise SystemExit("Results already exist. Use a fresh shared run ID.")

    if args.trace:
        print(f"Weave {project} receives prompts, tool outputs and diffs.", flush=True)
        weave.init(project)
    try:
        start = time.monotonic() + (args.start_at - time.time())
        if time.monotonic() >= start:
            raise SystemExit("Shared start already passed. Choose a future start and relaunch both runners.")
        print(f"{args.endpoint.upper()} waiting for shared start "
              f"{datetime.fromtimestamp(args.start_at, timezone.utc).isoformat()}", flush=True)

        states: dict[str, dict] = {}
        calls = []
        lock = threading.Lock()
        base_tags = {"run_id": args.run_id, "endpoint": args.endpoint, "phase": phase}

        def elapsed() -> float:
            return time.monotonic() - start

        def wait_until(offset_s: float) -> None:
            time.sleep(max(0.0, start + offset_s - time.monotonic()))

        with private_file(log_path) as log:
            def emit(event: str, **data) -> None:
                # Called with the lock held, so lines and state transitions agree.
                log.write(json.dumps({**base_tags, "event": event,
                                      "observed_s": round(elapsed(), 3), **data}) + "\n")
                log.flush()

            def attempt(row: dict) -> None:
                aid = row["arrival_id"]
                task = tasks[row["task_id"]]
                tags = {**base_tags, "arrival_id": aid, "task_id": task["task_id"],
                        "is_repeat": row.get("is_repeat", False)}
                with lock:
                    begun = elapsed()
                    states[aid]["started_s"] = begun
                    emit("started", **row, started_s=round(begun, 3),
                         queue_s=round(begun - states[aid]["submitted_s"], 3))
                result = {}
                call = None
                error_type = None
                try:
                    model = CodingAgentModel(
                        label=spec.label, spec=spec.to_dict(), suite=args.run_id,
                        profile="strict", max_turns=args.max_turns, max_wall_s=120.0,
                        stream=True, allow_any_command=False, isolate_tools=True,
                    )
                    with weave.attributes(tags):
                        result, call = predict_attempt(
                            model, args.trace, task_id=task["task_id"], prompt=task["prompt"],
                            repo=task["repo"], base_sha=task["base_sha"],
                            mode=task.get("mode") or "edit", category=task.get("category"),
                        )
                except Exception as exc:
                    error_type = type(exc).__name__
                finally:
                    ended = elapsed()
                    with lock:
                        states[aid]["finished_s"] = ended
                        states[aid]["stop_reason"] = result.get("stop_reason") or (
                            "runner_error" if error_type else None)
                        if call is not None:
                            calls.append((call, task["task_id"], aid, timing_note(
                                args.endpoint, row["offset_s"], states[aid]["submitted_s"],
                                begun, ended,
                            )))
                        metrics = {key: result.get(key) for key in SUMMARY_FIELDS}
                        metrics["stop_reason"] = states[aid]["stop_reason"]
                        emit("finished", **row, finished_s=round(ended, 3),
                             within_window=ended <= duration_s, error_type=error_type,
                             weave_call_id=call.id if call else None, **metrics)

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for row in schedule:
                    wait_until(row["offset_s"])
                    with lock:
                        submitted = elapsed()
                        states[row["arrival_id"]] = {"submitted_s": submitted}
                        emit("submitted", **row, submitted_s=round(submitted, 3),
                             scheduler_lag_s=round(submitted - row["offset_s"], 3))
                        pool.submit(attempt, row)
                    print(f"{args.endpoint.upper()} submitted {row['arrival_id']} "
                          f"at {submitted:.2f}s (planned {row['offset_s']}s)", flush=True)

                wait_until(duration_s)
                with lock:
                    terminal = [aid for aid, s in states.items()
                                if s.get("finished_s", float("inf")) <= duration_s]
                    queued = [aid for aid, s in states.items() if s["submitted_s"] <= duration_s
                              and s.get("started_s", float("inf")) > duration_s]
                    running = [aid for aid, s in states.items()
                               if s.get("started_s", float("inf")) <= duration_s
                               and s.get("finished_s", float("inf")) > duration_s]
                    summary = {**base_tags, "planned_arrivals": len(schedule),
                               "window_s": duration_s, "workers": args.workers,
                               "max_turns": args.max_turns, **manifest_hashes,
                               "terminal_at_cutoff": terminal,
                               "queued_at_cutoff": queued, "running_at_cutoff": running,
                               "idle_windows_s": idle_windows(states, duration_s)}
                    emit("measurement_cutoff", **{k: v for k, v in summary.items() if k not in base_tags})
                print(f"{args.endpoint.upper()} measurement window ended; draining any outstanding work.",
                      flush=True)

            summary["drained_at_s"] = round(elapsed(), 3)
            summary["terminal_after_cutoff"] = [aid for aid, s in states.items()
                                                 if s.get("finished_s", 0) > duration_s]
            summary["attempt_errors"] = {aid: s["stop_reason"] for aid, s in states.items()
                                         if s.get("stop_reason") in {"api_error", "setup_error", "runner_error"}}
            write_json(summary_path, summary)
            print(f"Saved: {log_path} and {summary_path}", flush=True)

        # Label the top-level calls after measurement; UI writes can't affect scheduling.
        for call, task_id, arrival_id, note in calls:
            try:
                call.feedback.add_note(f"Endpoint: {args.endpoint.upper()}\n{note}")
                call.set_display_name(f"[{args.endpoint.upper()}] {arrival_id} {task_id}")
            except Exception as exc:
                print(f"Weave labeling failed for {arrival_id}: {type(exc).__name__}", file=sys.stderr)
        if summary["attempt_errors"]:
            raise SystemExit("Some attempts failed; check the pilot logs before scaling up.")
    finally:
        if args.trace:
            weave.finish()




def report_inputs(run_id: str) -> tuple[list[dict], dict[str, dict]]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise SystemExit("Use letters, numbers, underscores, or hyphens for the run ID.")
    groups = [folder for folder in (RESULTS_DIR, FULL_RESULTS_DIR, CUSTOM_RESULTS_DIR)
              if any((folder / f"{run_id}-{ep}.jsonl").exists() for ep in ("si", "di"))]
    if len(groups) != 1:
        raise SystemExit(f"Could not uniquely locate logs for {run_id} in pilot_results/, full_results/, or custom_results/.")
    folder = groups[0]
    rows_by_endpoint, reports = {}, {}
    shared_fingerprint = None
    for ep in ("si", "di"):
        path = folder / f"{run_id}-{ep}.jsonl"
        summary_path = path.with_suffix(".json")
        if not path.is_file() or not summary_path.is_file():
            raise SystemExit(f"Wait for both runners to exit; missing completed results for {ep.upper()}.")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if summary.get("run_id") != run_id or summary.get("endpoint") != ep:
            raise SystemExit(f"Mismatched run ID or endpoint in {summary_path}.")
        fingerprint = tuple(summary.get(k) for k in ("window_s", "tasks_sha256", "schedule_sha256", "workload_sha256"))
        if shared_fingerprint is not None and fingerprint != shared_fingerprint:
            raise SystemExit("SI and DI measurement windows or workload hashes differ.")
        shared_fingerprint = fingerprint
        arrivals = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("run_id") != run_id or event.get("endpoint") != ep:
                raise SystemExit(f"Mismatched run ID or endpoint in {path}.")
            if "arrival_id" in event:
                entry = arrivals.setdefault(event["arrival_id"], {})
                if event["event"] in entry:
                    raise SystemExit(f"Duplicate {event['event']} for {event['arrival_id']} in {path}.")
                entry[event["event"]] = event
        if len(arrivals) != summary["planned_arrivals"]:
            raise SystemExit(f"Arrival count in {path} does not match the summary.")
        rows = []
        for aid, events in arrivals.items():
            submitted = events.get("submitted")
            if not submitted:
                raise SystemExit(f"Missing submitted event for {aid} in {path}.")
            rows.append({"arrival_id": aid, "task_id": submitted["task_id"],
                         "offset_s": submitted["offset_s"], "is_repeat": submitted.get("is_repeat", False)})
        rows_by_endpoint[ep] = sorted(rows, key=lambda row: (row["offset_s"], row["arrival_id"]))
        reports[ep] = {"arrivals": arrivals, "summary": summary}
    if rows_by_endpoint["si"] != rows_by_endpoint["di"]:
        raise SystemExit("Cannot pair results: SI and DI scheduled inputs differ.")
    return rows_by_endpoint["si"], reports


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank quantile; called only for non-empty samples."""
    return sorted(values)[math.ceil(q * len(values)) - 1]


def benchmark_idle_metrics(run: dict) -> dict:
    """Time with no submitted session queued or running; not GPU idle time."""
    summary = run["summary"]
    window_s = summary["window_s"]
    if not math.isfinite(window_s) or window_s <= 0:
        raise SystemExit("The measurement window must be finite and positive.")
    windows = summary.get("idle_windows_s")
    if windows is None:
        # Older summaries may not contain the cutoff snapshot. Reconstruct it
        # from events, counting unfinished submitted sessions as still pending.
        states = {}
        for aid, events in run["arrivals"].items():
            state = {"submitted_s": events["submitted"]["submitted_s"]}
            if "finished" in events:
                state["finished_s"] = events["finished"]["finished_s"]
            states[aid] = state
        windows = idle_windows(states, window_s)
    cursor = 0.0
    for start, end in windows:
        if not (cursor <= start <= end <= window_s):
            raise SystemExit("Benchmark idle intervals must be ordered and within the measurement window.")
        cursor = end
    idle_s = math.fsum(end - start for start, end in windows)
    return {"benchmark_idle_s": round(idle_s, 3),
            "benchmark_idle_pct": round(100 * idle_s / window_s, 4)}


def estimate_si_session_usd(terminal_event: dict) -> float | None:
    tokens = [terminal_event.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens")]
    if any(type(n) is not int or n < 0 for n in tokens):
        return None
    total_input, cached, output = tokens
    if cached > total_input:
        return None
    uncached_rate, cached_rate, output_rate = SI_USD_PER_MILLION
    return ((total_input - cached) * uncached_rate + cached * cached_rate + output * output_rate) / 1_000_000


def publish_report(run_id: str, project: str | None = None,
                   si_cost_usd: float | None = None, di_cost_usd: float | None = None,
                   di_gpu_hour_usd: float = DEFAULT_B300_USD_PER_GPU_HOUR,
                   di_gpu_count: int = DEFAULT_B300_GPU_COUNT) -> None:
    if not math.isfinite(di_gpu_hour_usd) or di_gpu_hour_usd <= 0 or di_gpu_count < 1:
        raise SystemExit("DI GPU count and hourly rate must be positive and the rate finite.")
    if any(v is not None and (not math.isfinite(v) or v < 0) for v in (si_cost_usd, di_cost_usd)):
        raise SystemExit("Billing inputs must be finite, nonnegative totals in USD.")
    rows, reports = report_inputs(run_id)
    if not rows:
        raise SystemExit("No scheduled arrivals to publish.")
    if not os.environ.get("WANDB_API_KEY", "").strip() and sys.stdin.isatty():
        os.environ["WANDB_API_KEY"] = getpass("W&B key for Weave: ").strip()
    required_env("WANDB_API_KEY")
    project = project or required_env("WEAVE_PROJECT")
    if not re.fullmatch(r"[^/\s]+/[^/\s]+", project):
        raise SystemExit("Weave project must be in team/project format.")
    if not hasattr(weave, "EvaluationLogger"):
        raise SystemExit("This Weave SDK version has no EvaluationLogger. Install the locked runner environment.")
    di_idle = benchmark_idle_metrics(reports["di"])
    weave.init(project)
    try:
        dataset_name = f"{run_id}-arrivals"
        dataset = weave.Dataset(name=dataset_name, rows=rows)
        weave.publish(dataset)
        scorers = ["end_to_end_to_stop_s", "end_to_end_to_finish_s", "run_s", "queue_s",
                   "agent_finished", "ended_within_window", "input_tokens", "cached_input_tokens",
                   "output_tokens", "mean_turn_ttft_s"]
        for ep, billed_cost in (("si", si_cost_usd), ("di", di_cost_usd)):
            basis = "forge_deepseek_v4_pro_0813_token_list_prices" if ep == "si" else "b300_fixed_capacity_run_total"
            ev = weave.EvaluationLogger(
                name=f"{run_id}-{ep.upper()}", model=f"deepseek-v4-pro-{ep}",
                dataset=dataset_name, scorers=scorers + (["estimated_session_cost_usd"] if ep == "si" else []),
                eval_attributes={"run_id": run_id, "endpoint": ep, "grading": "none", "cost_basis": basis},
            )
            run = reports[ep]
            totals = {"offered_sessions": len(rows), "started_sessions": 0, "ended_sessions": 0,
                      "agent_finished_sessions": 0, "turn_limit_sessions": 0, "error_sessions": 0,
                      "timeout_sessions": 0, "ended_after_cutoff_sessions": 0,
                      "measurement_window_s": run["summary"]["window_s"]}
            window_hours = totals["measurement_window_s"] / 3600
            totals["scheduled_sessions_per_hour"] = round(len(rows) / window_hours, 4)
            finish_times, cost_samples = [], []
            di_billable_hours = math.ceil(totals["measurement_window_s"] / 3600)
            di_capacity_cost = di_gpu_hour_usd * di_gpu_count * di_billable_hours
            for i, row in enumerate(rows):
                entry = run["arrivals"][row["arrival_id"]]
                submitted, start, end = entry["submitted"], entry.get("started"), entry.get("finished")
                outcome = (end.get("stop_reason") or "unknown") if end else "no_terminal_event"
                agent_finished = end is not None and outcome == "finished" and end.get("finished") is True
                totals["started_sessions"] += start is not None
                totals["ended_sessions"] += end is not None
                totals["agent_finished_sessions"] += agent_finished
                totals["turn_limit_sessions"] += outcome == "max_turns"
                totals["timeout_sessions"] += outcome == "timeout"
                totals["error_sessions"] += outcome in {"api_error", "setup_error", "runner_error"}
                totals["ended_after_cutoff_sessions"] += end is not None and end.get("within_window") is False
                metrics = {"agent_finished": agent_finished,
                           "ended_within_window": end is not None and end.get("within_window") is True}
                if start:
                    metrics["queue_s"] = round(start["started_s"] - submitted["submitted_s"], 3)
                if end:
                    stop_s = round(end["finished_s"] - row["offset_s"], 3)
                    metrics["end_to_end_to_stop_s"] = stop_s
                    if agent_finished:
                        metrics["end_to_end_to_finish_s"] = stop_s
                        if metrics["ended_within_window"]:
                            finish_times.append(stop_s)
                    if start:
                        metrics["run_s"] = round(end["finished_s"] - start["started_s"], 3)
                    for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
                        if end.get(key) is not None:
                            metrics[key] = end[key]
                    if end.get("ttft_s") is not None:
                        metrics["mean_turn_ttft_s"] = end["ttft_s"]
                cost = estimate_si_session_usd(end or {}) if ep == "si" else None
                if cost is not None:
                    metrics["estimated_session_cost_usd"] = cost
                    cost_samples.append(cost)
                ev.log_example(
                    inputs=dataset.rows[i],
                    output={"stop_reason": outcome, "weave_call_id": (end or {}).get("weave_call_id"), **metrics},
                    scores=metrics,
                )
            totals["in_window_finish_samples"] = len(finish_times)
            if finish_times:
                totals["median_end_to_end_to_finish_s"] = median(finish_times)
                totals["p90_end_to_end_to_finish_s"] = percentile(finish_times, .9)
            if ep == "di":
                totals["assumed_di_gpu_count"] = di_gpu_count
                totals["estimated_di_billable_hours"] = di_billable_hours
                totals["assumed_di_usd_per_gpu_hour"] = di_gpu_hour_usd
                totals["estimated_total_cost_usd"] = di_capacity_cost
                totals.update(di_idle)
                print(f"DI benchmark idle: {di_idle['benchmark_idle_s']:.3f} s "
                      f"({di_idle['benchmark_idle_pct']:.2f}%; no queued or running sessions)", flush=True)
                print(f"DI estimated total for full window: ${di_capacity_cost:.6f}", flush=True)
            else:
                totals["costed_sessions"] = len(cost_samples)
                if len(cost_samples) == len(rows):
                    total = math.fsum(cost_samples)
                    totals["estimated_total_cost_usd"] = total
                    totals["estimated_cost_per_offered_session_usd"] = total / len(rows)
                    print(f"SI estimated total: ${total:.6f}; per offered session: ${total / len(rows):.6f}", flush=True)
                else:
                    print(f"SI: usable token usage for {len(cost_samples)}/{len(rows)} sessions; "
                          "not reporting a full-run cost.", flush=True)
                if cost_samples:
                    med = median(cost_samples)
                    totals["median_estimated_session_cost_usd"] = med
                    print(f"SI median session estimate: ${med:.6f}", flush=True)
            if billed_cost is not None:
                totals["billed_serving_cost_usd"] = billed_cost
                if ep == "si":
                    totals["cost_per_offered_session_usd"] = billed_cost / len(rows)
            ev.log_summary(totals)
            print(f"Published {run_id}-{ep.upper()} ({len(rows)} matched arrivals)", flush=True)
    finally:
        weave.finish()
    print("In your Weave project, open Evals, select both newly published entries, and click Compare.")


def start_pair(config_path: Path | None, workers: int, max_turns: int, full: bool = False, busier: bool = False, report: bool = False,
               workload: Path | None = None, *, repo: str, trace: bool,
               di_gpu_hour_usd: float = DEFAULT_B300_USD_PER_GPU_HOUR,
               di_gpu_count: int = DEFAULT_B300_GPU_COUNT) -> None:
    """Set up and launch both endpoints with one command, using frozen inputs."""
    manifest, digest = read_workload(workload) if workload is not None else (None, None)
    tasks, schedule = read_inputs(repo=repo, check_cache=False, full=full, busier=busier, manifest=manifest)
    config = {}
    if config_path is not None:
        _, config = read_json(config_path)
        if not isinstance(config, dict) or set(config) - {"SI_PROJECT", "DI_MODEL"}:
            raise ValueError("--config accepts SI_PROJECT and DI_MODEL only.")

    # Endpoint and trace destinations come from the operator's environment.
    env = {key: os.environ[key] for key in (
        "HOME", "PATH", "TMPDIR", "LANG", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
        "CODING_EVAL_DATA_DIR", "CODING_EVAL_CACHE", "DOCKER_HOST", "DOCKER_CONTEXT",
        "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "DOCKER_CONFIG",
    ) if key in os.environ}
    env["DI_BASE_URL"] = https_url(required_env("DI_BASE_URL"), gateway=True)
    for key in ("SI_PROJECT", "DI_MODEL"):
        env[key] = os.environ.get(key) or config.get(key)
        if not isinstance(env[key], str) or not env[key].strip():
            raise ValueError(f"Set {key} in the environment or explicit config.")
    if trace or report:
        env["WEAVE_PROJECT"] = required_env("WEAVE_PROJECT")
        if not re.fullmatch(r"[^/\s]+/[^/\s]+", env["WEAVE_PROJECT"]):
            raise ValueError("WEAVE_PROJECT must be in team/project format.")
    print(f"SI: https://api.inference.wandb.ai/v1 | DI: {env['DI_BASE_URL']}", flush=True)
    print(f"Approved repository: {repo} | Up to {2 * len(schedule) * max_turns} model turns before retries.", flush=True)
    if trace:
        print(f"Weave {env['WEAVE_PROJECT']} receives prompts, tool outputs and diffs.", flush=True)
    if report:
        print(f"Summary report destination: {env['WEAVE_PROJECT']}", flush=True)

    check_worker_image()

    def credential(key, label):
        value = os.environ.get(key, "").strip()
        if not value and sys.stdin.isatty():
            value = getpass(f"{label}: ").strip()
        if not value:
            raise ValueError(f"Set {key} before starting.")
        return value

    env["SI_API_KEY"] = os.environ.get("SI_API_KEY") or os.environ.get("WANDB_API_KEY") or credential("SI_API_KEY", "Serverless key")
    env["DI_API_KEY"] = credential("DI_API_KEY", "Dedicated gateway key")
    if trace or report:
        env["WANDB_API_KEY"] = credential("WANDB_API_KEY", "W&B key")

    # Replay only the independently authorized mirror that was prepared locally.
    check_mirror(repo, repo_cache_dir(repo, DEFAULT_CACHE_DIR), {t["base_sha"] for t in tasks.values()})

    phase = "custom" if workload is not None else "busier" if busier else "full" if full else "pilot"
    profile_args = (["--workload", str(workload.resolve()), "--workload-sha256", digest]
                    if workload is not None else ["--busier"] if busier else ["--full"] if full else [])
    run_id = f"deepseek-{phase}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:6]}"
    start_at = int(time.time()) + 20
    print(f"Run ID: {run_id} | {len(schedule)} scheduled arrivals per endpoint", flush=True)
    children = {}
    try:
        for endpoint in ("si", "di"):
            child_env = dict(env)
            child_env.pop("DI_API_KEY" if endpoint == "si" else "SI_API_KEY")
            if not trace:
                child_env.pop("WANDB_API_KEY", None)
            children[endpoint] = subprocess.Popen([
                sys.executable, str(Path(__file__).resolve()), "run", "--endpoint", endpoint,
                "--run-id", run_id, "--start-at", str(start_at), "--workers", str(workers),
                "--max-turns", str(max_turns),
                "--repo", repo,
            ] + profile_args + (["--trace"] if trace else []), env=child_env)
        # Catch setup errors before the shared start where possible.
        while time.time() < start_at:
            for endpoint, child in children.items():
                status = child.poll()
                if status is not None:
                    raise SystemExit(f"{endpoint.upper()} exited before the shared start (exit {status}).")
            time.sleep(0.25)
        statuses = {endpoint: child.wait() for endpoint, child in children.items()}
        print(f"Run: {run_id} | SI exit: {statuses['si']} | DI exit: {statuses['di']}", flush=True)
        if report:
            os.environ["WANDB_API_KEY"] = env["WANDB_API_KEY"]
            try:
                publish_report(run_id, project=env["WEAVE_PROJECT"],
                               di_gpu_hour_usd=di_gpu_hour_usd, di_gpu_count=di_gpu_count)
            except Exception as exc:
                raise SystemExit(f"Run logs were kept, but publishing failed ({type(exc).__name__}). "
                                 f"Retry report --run-id {run_id} --di-gpu-hour-usd {di_gpu_hour_usd} "
                                 f"--di-gpu-count {di_gpu_count}; do not rerun inference.") from exc
        if any(statuses.values()):
            raise SystemExit("A runner exited with errors. Check the saved results before retrying.")
    except KeyboardInterrupt:
        raise SystemExit("Pilot interrupted. Check the local results folder for partial logs.") from None
    finally:
        for child in children.values():
            if child.poll() is None:
                child.terminate()
        for child in children.values():
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def positive_gpu_rate(value: str) -> float:
    rate = float(value)
    if not math.isfinite(rate) or rate <= 0:
        raise argparse.ArgumentTypeError("Expected a finite, positive USD rate per GPU-hour.")
    return rate


def positive_gpu_count(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("Expected a positive GPU count.")
    return count


def add_di_pricing_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--di-gpu-hour-usd", type=positive_gpu_rate, default=DEFAULT_B300_USD_PER_GPU_HOUR,
                        help="DI estimate in USD per GPU-hour (default: %(default)s)")
    parser.add_argument("--di-gpu-count", type=positive_gpu_count, default=DEFAULT_B300_GPU_COUNT,
                        help="Provisioned GPU count used in the DI estimate (default: %(default)s)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--repo", required=True, type=approved_repo)
    prep.add_argument("--source-task-file", type=Path, default=(DATA_DIR / "smoke_tasks.json"))
    full_prep = commands.add_parser("prepare-full", help="Freeze three-hour workload files")
    full_prep.add_argument("--repo", required=True, type=approved_repo, help="Approved repository URL or local path")
    full_prep.add_argument("--seed", type=int, default=2026)
    full_prep.add_argument("--reuse-quick-edits", action="store_true", help="Allow a smaller quick-edit pool to fill the scheduled quick-edit slots")
    busy_prep = commands.add_parser("prepare-busier", help="Freeze a busier three-hour schedule")
    busy_prep.add_argument("--repo", type=approved_repo, help="Approved repository; needed only if baseline files do not exist")
    busy_prep.add_argument("--seed", type=int, default=2026)
    busy_prep.add_argument("--reuse-quick-edits", action="store_true", help="Allow quick-edit repeats when creating the baseline files")
    start = commands.add_parser("start", help="Launch SI and DI together")
    start.add_argument("--repo", type=approved_repo, required=True)
    start_profile = start.add_mutually_exclusive_group()
    start_profile.add_argument("--full", action="store_true", help="Use the original three-hour workload")
    start_profile.add_argument("--busier", action="store_true", help="Use the busier three-hour workload")
    start_profile.add_argument("--workload", type=Path, help="Replay a frozen custom manifest")
    custom = commands.add_parser("start-custom", help="Freeze a repo workload, then launch SI and DI")
    custom.add_argument("--repo", required=True, type=approved_repo, help="Approved repository URL or local path")
    custom.add_argument("--duration", required=True, type=parse_duration, help="Measurement window, e.g. 45m or 3h")
    custom.add_argument("--arrivals-per-hour", type=float, default=DEFAULT_ARRIVALS_PER_HOUR)
    custom.add_argument("--arrival-pattern", choices=("even", "random"), default="even",
                        help="Even spacing or seeded random arrivals; both keep the same arrival count")
    custom.add_argument("--workload", type=Path, default=(DATA_DIR / "custom_workload.json"), help="New manifest path")
    custom.add_argument("--seed", type=int, default=2026)
    custom.add_argument("--allow-repeats", action="store_true", help="Reuse tasks only if the distinct pool is too small")
    custom.add_argument("--prepare-only", action="store_true", help="Write the manifest for review without launching")
    for launch in (start, custom):
        launch.add_argument("--report", action="store_true", help="Publish a Weave Evals comparison after both runs")
        add_di_pricing_args(launch)
        launch.add_argument("--trace", action="store_true", help="Upload full traces to WEAVE_PROJECT")
        launch.add_argument("--config", type=Path, help="Optional explicit SI_PROJECT and DI_MODEL settings")
        launch.add_argument("--workers", type=int, choices=range(1, 9), default=2)
        launch.add_argument("--max-turns", type=int, choices=range(1, 51), default=12)
    runner = commands.add_parser("run")
    runner.add_argument("--repo", type=approved_repo, required=True)
    runner.add_argument("--trace", action="store_true", help="Upload full traces to WEAVE_PROJECT")
    runner_profile = runner.add_mutually_exclusive_group()
    runner_profile.add_argument("--full", action="store_true")
    runner_profile.add_argument("--busier", action="store_true")
    runner_profile.add_argument("--workload", type=Path)
    runner.add_argument("--workload-sha256", help=argparse.SUPPRESS)
    runner.add_argument("--endpoint", choices=("si", "di"), required=True)
    runner.add_argument("--run-id", required=True)
    runner.add_argument("--start-at", type=int, required=True, help="Shared Unix timestamp (seconds)")
    runner.add_argument("--workers", type=int, choices=range(1, 9), default=2)
    runner.add_argument("--max-turns", type=int, choices=range(1, 51), default=12)
    backfill = commands.add_parser("backfill-timing", help="Add timing notes to a completed pilot")
    backfill.add_argument("--run-id", required=True)
    backfill.add_argument("--full", action="store_true")
    report = commands.add_parser("report", help="Publish saved results to Weave Evals, without rerunning inference")
    report.add_argument("--run-id", required=True)
    report.add_argument("--project", help="Weave team/project; defaults to WEAVE_PROJECT")
    report.add_argument("--si-cost-usd", type=float, help="Optional billed SI total for the measurement window")
    report.add_argument("--di-cost-usd", type=float, help="Optional billed DI total for the measurement window")
    add_di_pricing_args(report)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.source_task_file, args.repo)
    elif args.command == "prepare-full":
        prepare_full(args.repo, args.seed, args.reuse_quick_edits)
    elif args.command == "prepare-busier":
        prepare_busier(args.repo, args.seed, args.reuse_quick_edits)
    elif args.command == "start-custom":
        prepare_custom(args.repo, args.duration, args.arrivals_per_hour, args.seed,
                       args.workload, args.allow_repeats, args.arrival_pattern)
        if not args.prepare_only:
            start_pair(args.config, args.workers, args.max_turns, report=args.report, workload=args.workload,
                       repo=args.repo, trace=args.trace, di_gpu_hour_usd=args.di_gpu_hour_usd, di_gpu_count=args.di_gpu_count)
    elif args.command == "start":
        start_pair(args.config, args.workers, args.max_turns, args.full, args.busier, args.report, args.workload,
                   repo=args.repo, trace=args.trace, di_gpu_hour_usd=args.di_gpu_hour_usd, di_gpu_count=args.di_gpu_count)
    elif args.command == "report":
        publish_report(args.run_id, project=args.project, si_cost_usd=args.si_cost_usd, di_cost_usd=args.di_cost_usd,
                       di_gpu_hour_usd=args.di_gpu_hour_usd, di_gpu_count=args.di_gpu_count)
    elif args.command == "backfill-timing":
        backfill_timing(args.run_id, args.full)
    else:
        run(args)


if __name__ == "__main__":
    main()
