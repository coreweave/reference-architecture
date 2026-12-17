# Serverless Inference vs Dedicated Inference Coding-Agent Cost Test

Replay the same coding-agent workload against CoreWeave Serverless Inference and Dedicated Inference to compare token-billed serving with GPU-hour capacity cost. The runner starts both endpoints from the same clock, task set, and frozen arrival schedule, then records queueing, run timing, token usage, completion/stop status, and Weave traces.

The test uses the copied `coding_eval` harness and DeepSeek V4 Pro on both endpoints. It does **not** grade code quality: `finished` means the agent ended normally, not that a reviewer or test suite accepted its edits. Treat this as a workload and serving-cost comparison, not a model-quality evaluation.


## What's here


| Path                | Purpose                                                                                                                                                 |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pilot_agent.py`    | Generates a workload from your repository and runs it against both endpoints. Writes local logs and summaries and can publish paired Weave evaluations. |
| `coding_eval/`      | Shared agent harness, task mining, endpoint adapters, and temporary workspace tools.                                                                    |
| `pilot_config.json` | Optional local configuration for non-secret endpoint and project settings.                                                                              |
| `custom_results/`   | Generated event logs and run summaries for custom workloads.                                                                                            |
| `smoke_agent.py` | One ungraded coding task against a single endpoint.                                                                              |


The workload manifest is generated locally. It freezes the tasks and arrival schedule so both endpoints receive the same workload. Keep it to replay the exact workload. Don’t commit manifests or raw results by default: they may contain repository-derived prompts or context.

## Prerequisites

* Python 3.12 and [`uv`](https://docs.astral.sh/uv/).
* Access to the approved source repository used by the task files. Its URL must be reachable by the machine running the test; use a repo and prompts you are permitted to send to model providers and log to Weave.
* A Weights &amp; Biases API key for Weave (`WANDB_API_KEY`).
* Serverless Inference access: `SI_API_KEY` (or `WANDB_API_KEY` if that key is accepted for Serverless Inference) and the correct `SI_PROJECT` in `team/project` format.
* Dedicated Inference access: `DI_API_KEY`, `DI_BASE_URL`, and `DI_MODEL`. Use the exact model name configured on the Dedicated Inference gateway. `DI_BASE_URL` should be the HTTPS API base URL ending in `/v1`.
* A Weave project (`WEAVE_PROJECT`, in `entity/project` format) where both endpoints can log.

The four command-line scripts run an ungraded DeepSeek workload and compare its cost on two endpoints. Use Python 3.12, Git and a local Linux Docker engine (Docker Desktop or an equivalent local engine on macOS). From this directory, install the locked Python environment and pull the worker image once.

```bash
uv venv --python 3.12
uv pip sync --require-hashes runner-requirements.txt
source .venv/bin/activate
docker pull python@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7
```

Set `DI_BASE_URL` to the trusted HTTPS gateway ending in `/v1`, `DI_MODEL` to its model ID and `SI_PROJECT` to your Serverless usage project. Supply `DI_API_KEY` and `SI_API_KEY` through your environment or secret manager. Serverless can also use `WANDB_API_KEY`. An optional, explicitly named pilot `--config` file accepts only `SI_PROJECT` and `DI_MODEL`.

Choose a trusted public or approved private Git repository. Use its HTTPS clone URL or absolute local checkout path consistently. Task preparation reads its Git history and can use existing GitHub credentials to retrieve PR descriptions. Review the prepared prompts before sending them to an endpoint.


## Set up

Clone or check out the branch that includes `inference/coding-agent-eval-si-di` and supports `start-custom`. From that directory, check the available options:

```bash
uv run --managed-python --script pilot_agent.py start-custom --help
```

## Run it

Choose an approved Git repository and a measurement window. The script mines tasks from that repository, generates and saves one arrival schedule, and runs it against both endpoints. No pregenerated task or schedule files are needed.

```bash
uv run --managed-python --script pilot_agent.py start-custom \
  --repo '/path/to/approved-repo' \
  --duration 30m \
  --arrivals-per-hour 20 \
  --workload si-di-workload-manifest.json \
  --report
```

* `--repo`: An approved Git repository URL or local checkout.
* `--duration`: A positive whole number followed by `s`, `m`, or `h`, such as `90s`, `30m`, or `2h`.
* `--arrivals-per-hour`: Offered sessions per hour per endpoint (default: `20`). The example schedules 10 sessions per endpoint. Use `--arrival-pattern random` for uneven gaps instead of the default even spacing.
* `--workload`: Where to save the generated manifest. Use a distinct filename for workloads you want to keep.
* `--report`: Publish paired Weave evaluations after both endpoints finish. Omit it to run without publishing the evaluations.

This command starts live inference. Work still in progress at the end of the measurement window is allowed to finish and is reported separately. Copy the shared run ID from the terminal. In Weave, open **Evals**, select `<run-id>-SI` and `<run-id>-DI`, and choose **Compare**.

To replay the exact same workload without mining tasks again, pass the saved manifest to `start`:

```bash
uv run --managed-python --script pilot_agent.py start \
  --workload si-di-workload-manifest.json \
  --report
```

### Publish a report from an existing run

`report` reads completed local logs and publishes a new pair of Weave Evals; it does not rerun inference or edit previously published entries:

```bash
uv run --managed-python --script pilot_agent.py report \
  --run-id 'PASTE_RUN_ID' \
  --project 'entity/project'
```

Use this to republish a completed workload after changing report logic. The default report estimates Serverless Inference session costs from logged token counts and the configured DeepSeek token-price snapshot. Dedicated Inference cost is recorded only as a **run-level total**, never assigned to individual sessions. The default Dedicated Inference estimate assumes one eight-GPU B300 replica for the full measurement window, including idle time, at the script's configured B300 hourly-rate assumption. These are estimates, not invoice totals; review the assumptions in `pilot_agent.py` and use its `--di-gpu-hour-usd` / `--di-gpu-count` options when appropriate.

## Reading the results

* **Arrival IDs** pair the same scheduled session across Serverless Inference and Dedicated Inference. Check that the task IDs and workload hashes match before comparing results.
* **Submitted, started, and finished events** distinguish arrival timing, queue wait, execution time, and work still running at the cutoff.
* **Idle windows** mean no submitted, queued, or running agent attempts during those intervals. They do not mean a Dedicated Inference deployment stopped billing or that its GPUs were at zero utilization.
* **Token counts** include input, cached input, and output usage returned by the endpoint. Missing usage is not treated as free; the report omits a complete Serverless Inference total if it cannot price every offered session.
* **Serverless Inference estimated session cost** is token-based. **Dedicated Inference estimated cost** is the fixed-capacity cost for the full window and appears only as a run summary; a GPU-hour charge is not a per-session cost.
* **`finished` / `stop_reason`** describe how the agent attempt ended, not whether its code change is correct. Review diffs or use a separate grading/test process if correctness is required.
* Compare actual billed spend separately when available. The built-in estimates use the pricing assumptions documented in the runner, not a billing-system export.

*Co-authored with AI from Glean · gen:1a790150d7e34967ab8a574b8e413b51.5 · 2026-12-16T20:48:23Z*