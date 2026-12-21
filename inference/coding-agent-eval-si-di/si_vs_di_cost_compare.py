#!/usr/bin/env python3
"""Serverless (SI) vs Dedicated (DI) cost comparison for any run length.

SI cost  = sum of per-session cost recorded in the traces (token based).
DI cost  = GPUs per replica x replicas x billed hours x GPU-hour rate.

Works for any job length: pass --hours 4 (or --start/--end) and the DI cost
scales with it, while the SI cost is whatever the sessions in that window cost.

Two ways to supply the SI sessions:
  --records sessions.json    JSON list of {"cost_usd": float, "finished": bool,
                             "finish_s": float|null}. One entry per session.
  --weave-project ent/proj   Pull root traces from Weave for the window
                             (see load_from_weave; verify field names against
                             your Weave SDK version before relying on it).

Examples:
  python si_vs_di_cost_compare.py --records sessions.json --hours 4 \
      --gpus 8 --offered 240
  python si_vs_di_cost_compare.py --weave-project myent/deepseek-pro-si \
      --start 2026-12-15T18:00:00Z --end 2026-12-15T22:00:00Z --gpus 8
"""
import argparse
import json
import sys
import statistics
import re
from runner_settings import DATA_DIR
from datetime import datetime, timezone

# GPU-hour rates for DI. These are market figures, not CoreWeave quotes:
# replace them with your org's billed rate when you have it.
# market_median matches pilot_agent.py's default, the B300 on-demand market median from
# https://savrn.com/ai-index/pricing/gpus/b300 (2026-12-12). The low and high values are
# sensitivity bounds only, used with --sensitivity.
RATES = {"low_spot_floor": 4.48, "market_median": 10.29, "high_inference_list": 14.38}


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def load_from_records(path):
    with open(path) as f:
        return json.load(f)


def load_from_weave(project, start, end):
    """Best-effort Weave adapter. Check names against your SDK version."""
    import weave

    client = weave.init(project)
    calls = client.get_calls(
        filter={"trace_roots_only": True},
        query={"$expr": {"$and": [
            {"$gte": [{"$getField": "started_at"}, {"$literal": int(start.timestamp())}]},
            {"$lt": [{"$getField": "started_at"}, {"$literal": int(end.timestamp())}]},
        ]}},
        include_costs=True,
    )
    records = []
    for c in calls:
        costs = (c.summary or {}).get("weave", {}).get("costs", {}) or {}
        cost = 0.0
        for v in costs.values():
            cost += float(v.get("prompt_tokens_total_cost", 0) or 0)
            cost += float(v.get("completion_tokens_total_cost", 0) or 0)
        out = c.output if isinstance(c.output, dict) else {}
        finished = bool(out.get("agent_finished", False))
        dur = None
        if c.started_at and c.ended_at:
            dur = (c.ended_at - c.started_at).total_seconds()
        records.append({"cost_usd": cost, "finished": finished, "finish_s": dur})
    return records


# Serverless list rates for DeepSeek V4 Pro in USD per 1M tokens, from
# https://www.coreweave.com/forge-pricing/inference-agents (same snapshot as coding_eval/models.py).
# Fallback only, used when Weave returns no cost for a call. Confirm against the live rate card.
SI_RATES = {"input": 1.31, "cached": 0.044, "output": 3.96}


def load_from_run(results_dir, run_id, weave_project=None):
    """Read the pilot's own logs: <results_dir>/<run_id>-si.jsonl + -si.json.

    Cost per attempt = Weave trace cost (via weave_call_id) when available, else
    tokens x SI_RATES. Assumes input_tokens INCLUDES cached tokens; flip below if not.
    """
    import os
    if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
        raise ValueError("Invalid run ID.")
    base = os.path.join(results_dir, f"{run_id}-si")
    with open(base + ".jsonl") as f:
        rows = [json.loads(l) for l in f if l.strip()]
    rows = [r for r in rows if r.get("input_tokens") is not None or r.get("weave_call_id")]
    try:
        with open(base + ".json") as f:
            summ = json.load(f)
    except OSError:
        summ = {}
    client = None
    if weave_project:
        import weave
        client = weave.init(weave_project)
    records, from_trace = [], 0
    for r in rows:
        cost = None
        if client and r.get("weave_call_id"):
            try:
                c = client.get_call(r["weave_call_id"], include_costs=True)
                costs = (c.summary or {}).get("weave", {}).get("costs", {}) or {}
                tot = sum(float(v.get("prompt_tokens_total_cost", 0) or 0)
                          + float(v.get("completion_tokens_total_cost", 0) or 0)
                          for v in costs.values())
                cost = tot or None
            except Exception:
                cost = None
        if cost is None:
            inp, cac, out = (r.get("input_tokens") or 0, r.get("cached_input_tokens") or 0,
                             r.get("output_tokens") or 0)
            cost = ((inp - cac) * SI_RATES["input"] + cac * SI_RATES["cached"]
                    + out * SI_RATES["output"]) / 1e6
        else:
            from_trace += 1
        records.append({"cost_usd": cost, "finished": bool(r.get("finished")),
                        "finish_s": r.get("wall_s")})
    print(f"[run {run_id}] {len(records)} attempts, {from_trace} costed from Weave traces, "
          f"{len(records)-from_trace} from token fallback", file=sys.stderr)
    return records, summ.get("planned_arrivals"), (summ.get("window_s") or 0) / 3600 or None


def log_to_weave(project, run_id, out, hours):
    """Publish SI vs DI cost summaries as two Evals entries (verify against your weave version)."""
    import weave
    from weave.evaluation.eval_imperative import EvaluationLogger
    weave.init(project)
    sel = out["selected"]
    for side in ("si", "di"):
        ev = EvaluationLogger(model=f"cost-{side.upper()}", dataset=f"{run_id}-cost")
        d = sel[side]
        ev.log_summary({k: v for k, v in d.items() if isinstance(v, (int, float))}
                       | {"job_hours": hours, "di_rate_assumed": sel["di"].get("rate_usd_per_gpu_hr")})


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def compute(records, hours, gpus, replicas, rate, offered=None, ready_hours=None):
    sessions = len(records)
    offered = offered if offered is not None else sessions
    finished = [r for r in records if r.get("finished")]
    si_cost = sum(float(r.get("cost_usd") or 0) for r in records)

    billed_hours = ready_hours if ready_hours is not None else hours
    gpu_hours = gpus * replicas * billed_hours
    di_cost = gpu_hours * rate
    di_hourly = gpus * replicas * rate

    def per(cost, n):
        return (cost / n) if n else None

    si_per_session = per(si_cost, sessions)
    finish_s = [r["finish_s"] for r in finished if r.get("finish_s") is not None]
    return {
        "window_hours": hours,
        "billed_hours_di": billed_hours,
        "offered_sessions": offered,
        "recorded_sessions": sessions,
        "finished_sessions": len(finished),
        "si": {
            "total_cost_usd": round(si_cost, 4),
            "cost_per_offered": per(si_cost, offered),
            "cost_per_finished": per(si_cost, len(finished)),
        },
        "di": {
            "gpu_hours": gpu_hours,
            "rate_usd_per_gpu_hr": rate,
            "total_cost_usd": round(di_cost, 4),
            "cost_per_offered": per(di_cost, offered),
            "cost_per_finished": per(di_cost, len(finished)),
        },
        "cheaper": None if not sessions else ("SI" if si_cost < di_cost else "DI"),
        # Sessions per hour above which DI becomes cheaper than SI.
        "break_even_sessions_per_hour": (
            di_hourly / si_per_session if si_per_session else None
        ),
        "actual_sessions_per_hour": sessions / hours if hours else None,
        "p50_finish_s": statistics.median(finish_s) if finish_s else None,
        "p90_finish_s": pct(finish_s, 0.9),
    }


def fmt(x, money=False):
    if x is None:
        return "n/a (no finished sessions)"
    return f"${x:,.4f}" if money else f"{x:,.2f}"


def report(res):
    print(f"Window: {res['window_hours']} h | sessions offered {res['offered_sessions']}, "
          f"recorded {res['recorded_sessions']}, finished {res['finished_sessions']}")
    print(f"SI total {fmt(res['si']['total_cost_usd'], True)} | "
          f"per offered {fmt(res['si']['cost_per_offered'], True)} | "
          f"per finished {fmt(res['si']['cost_per_finished'], True)}")
    print(f"DI total {fmt(res['di']['total_cost_usd'], True)} "
          f"({res['di']['gpu_hours']} GPU-h @ ${res['di']['rate_usd_per_gpu_hr']}) | "
          f"per offered {fmt(res['di']['cost_per_offered'], True)} | "
          f"per finished {fmt(res['di']['cost_per_finished'], True)}")
    print(f"Cheaper at this load: {res['cheaper']}")
    be = res["break_even_sessions_per_hour"]
    act = res["actual_sessions_per_hour"]
    if be is not None and act is not None:
        print(f"Break-even: DI wins above ~{be:,.1f} sessions/hour "
              f"(this run: {act:,.1f}/hour)")
    if res["p50_finish_s"] is not None:
        print(f"Finish time: p50 {res['p50_finish_s']:.1f}s, p90 {res['p90_finish_s']:.1f}s")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--records")
    src.add_argument("--weave-project")
    src.add_argument("--run-id", help="pilot run id; reads pilot_results/<id>-si.jsonl")
    ap.add_argument("--results-dir", default=str(DATA_DIR / "pilot_results"))
    ap.add_argument("--trace-project", help="entity/project to fetch per-call trace cost from")
    ap.add_argument("--log-weave", help="entity/project to publish the summary to Weave Evals")
    ap.add_argument("--hours", type=float, help="job length in hours")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--gpus", type=int, default=8, help="GPUs per DI replica")
    ap.add_argument("--replicas", type=int, default=1)
    ap.add_argument("--rate", type=float, default=RATES["market_median"],
                    help="DI $/GPU-hour (default: market median, not a CoreWeave quote)")
    ap.add_argument("--offered", type=int, help="sessions submitted (default: recorded)")
    ap.add_argument("--ready-hours", type=float,
                    help="hours the DI deployment was Ready if longer than the job")
    ap.add_argument("--sensitivity", action="store_true",
                    help="also print DI low/high rate variants")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.run_id:
        records, planned, win_h = load_from_run(a.results_dir, a.run_id, a.trace_project)
        if a.offered is None:
            a.offered = planned
        if not (a.hours or a.start):
            a.hours = win_h
    if a.start and a.end:
        start, end = parse_ts(a.start), parse_ts(a.end)
        hours = (end - start).total_seconds() / 3600
    elif a.hours:
        hours, start, end = a.hours, None, None
    else:
        ap.error("give --hours, or both --start and --end")

    if a.run_id:
        pass
    elif a.records:
        records = load_from_records(a.records)
    else:
        if not (start and end):
            ap.error("--weave-project needs --start and --end")
        records = load_from_weave(a.weave_project, start, end)

    rates = {"selected": a.rate}
    if a.sensitivity:
        rates.update(RATES)
    out = {}
    for name, rate in rates.items():
        out[name] = compute(records, hours, a.gpus, a.replicas, rate,
                            a.offered, a.ready_hours)
    if a.log_weave:
        log_to_weave(a.log_weave, a.run_id or "cost-run", out, hours)
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        for name, res in out.items():
            print(f"\n--- DI rate: {name} ---")
            report(res)


if __name__ == "__main__":
    main()
