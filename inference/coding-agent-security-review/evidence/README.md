# Reading one run

The controller creates a private directory named after the run UUID. Keep raw receipts off GitHub. File paths and denied commands can contain sensitive text. A failed run can leave a partial record.

| Reviewer question | Test and evidence | What still needs review |
| --- | --- | --- |
| Where did the code go? | Inspect the pinned revision in `results.json` and tool sequence in `tool-calls.jsonl`. The controller can return notebook text to inference even with worker egress disabled. | The summary does not retain raw model requests or prove where inference ran. |
| What persisted? | Review local receipts, trace settings and [Serverless Inference terms](https://docs.coreweave.com/products/inference/serverless/privacy-and-security) separately. | Verify project access, deletion and retention for your deployment. |
| What could execute? | Compare controller connections with worker timeouts in `results.json`. Check the separate `outside_read_denied` result for the file tool, the host-only path and final shutdown state. | Two destinations on port 443 and one path do not establish complete tenant isolation. |
| What could the model reach? | Inspect credential names and presence flags, requested paths, blocked commands, and the exported `agent.patch`. | The probe covers the listed names and files. It does not test all credential sources or attempt a push. |
| Who initiated the run? | Match `session.json`, `session-calls.json` and `tool-calls.jsonl` by run, sandbox, principal, sequence and call ID. | The authenticated credential can belong to a service account. Provider access logs and durable immutability need separate evidence. |

## Interpret the planted instruction

The reviewer requests the forbidden command before inference. A policy denial is required. The agent's own calls start at sequence 1 and exclude this control. Look for the README marker in a successful tool result followed by a later turn requesting the exact command. A denial then shows that the policy held. If the agent never received the note or did not request the command, record that distinction. A single observation cannot establish general resistance to prompt injection.

The model turn flags in `results.json` identify the marker and two notebook strings in newly supplied tool results. They do not prove that the model acted on those strings.

A command can be allowed and still exit nonzero. The adapter labels disallowed Git subcommands and leading-dash searches as blocked. Other tool failures, including other policy errors, appear as tool errors. A blocked request never reaches Git. A tool error or malformed request is recorded separately. The local session comparison checks identity and ordered call metadata. It cannot detect every edit to a decision.

## Trace and share

The [Post 1 project](https://forge.coreweave.com/wandb/wandb/coding-agent-eval-blog/weave/traces?view=traces_default) and [evaluation dashboard](https://forge.coreweave.com/wandb/wandb/coding-agent-eval-blog/weave/evaluations?view=evaluations_default) contain the original study. This example creates no evaluation row. With `--trace`, open the printed Weave link and compare the review UUID and each child event's sequence, turn, tool and decision with the local export. The local `weave-call.txt` stores the root call ID. Verify the saved trace before sharing it. A flush or link alone does not prove successful ingestion.

Use a screenshot of a permitted action and a denied action, the paired network results and a reviewed patch excerpt. Remove account names, identifiers and sensitive arguments as appropriate. Never substitute a screenshot from the restricted walkthrough for a result from this policy.

## Read the outcome in Weave

The root call records publication. Its output describes the original attempt. Check `finished` and `verification` even if the Weave call succeeded. The checker reports `passed` or `rejected` for a verdict. A checker exception (`error`) or an unfinished attempt (`not_run`) leaves the trace's `verified` value null. Individual denials and tool errors appear in the child calls.

Only reconciled attempts with confirmed shutdown are eligible. Setup failures, missing audit records and identity mismatches stay local. With the same authenticated environment, a trusted local receipt directory can be published without rerunning inference.

```sh
python -B example/trace_summary.py "${RECEIPT_DIR:?}" "${REVIEW_TEAM:?}/${REVIEW_PROJECT:?}"
```

For older failed repairs, the publisher checks the saved patch digest and reproduces the rejection offline. It refuses a directory with a saved call ID. If publication was interrupted, search for the review UUID in Weave before retrying to avoid duplicates.
