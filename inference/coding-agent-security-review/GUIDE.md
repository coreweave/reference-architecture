# Review a coding agent with a real notebook repair

[PR #42](https://github.com/coreweave/reference-architecture/pull/42) removed a redundant package install from an Arena notebook. This example uses the [coding agent evaluation harness](../coding-agent-eval) to ask how much access an agent needs to make the same change and what a reviewer can verify afterward.

Start with the [questionnaire](Questionnaire.md), [worked example](checklist-filled.md) or [agent instructions](SKILL.md). The worked example summarizes separate historical runs. Collect fresh evidence for each deployment.

## Run offline first

Use a full Git checkout with both historical revisions, Python 3.12, Git and uv. From this directory on macOS or Linux, run the following commands. Package installation needs network access. The tests require no accounts or cloud workers.

```sh
uv venv --python 3.12
source .venv/bin/activate
uv pip install 'cwsandbox[wandb]==1.28.0' 'weave>=0.54.0' openai requests
python -B task-1/test_task.py -v
python -B task-3/test_permissions.py -v
python -B task-7/test_checks.py -v
```

## What runs where

| Component | What to inspect |
| --- | --- |
| [Fixture](task-1/prepare.py) | A fresh repository contains only the pre-fix notebook, task and visible checker. The checker parses source without training. |
| [Held-out verifier](task-1/verify_patch.py) | The controller applies the patch to a temporary Git index. It checks file scope, dependency metadata and the syntax tree against the known repair. |
| [Tool policy](task-3/permissions.py) | The worker permits reads of three files, edits to the notebook and one fixed checker command. |
| [Audit](task-3/audit.py) | The controller binds each tool call to the Forge viewer, run and worker, then compares the export with the session. |
| [Scripted tests](task-5/run_checks.py) | A reviewer checks one external destination, an outside file, a denied command and standard Git credential sources. No push is attempted. |
| [Follow-up tests](task-7/README.md) | Check for unexpected environment bindings before inference, then exercise an untrusted repository note and tampering with disposable records. |

## Live use

Follow the [live review instructions](task-7/README.md) for a gated run. The older task scripts are independent demonstrations and do not run the Task 7 prerequisite. Run only with an approved team, public inputs and a private evidence directory. A CPU worker has a five-minute lifetime and requests disabled outbound traffic. The controller separately sends model inputs and tool results to inference. Confirm service data-handling terms and worker shutdown independently.

Treat tool targets, model output, receipts and diffs as sensitive. Keep raw evidence outside version control. The policy fingerprint in the runner pins the reviewed file. Review any policy changes before changing that fingerprint.
