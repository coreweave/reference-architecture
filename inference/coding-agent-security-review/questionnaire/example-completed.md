# PR #42 security review • December 11, 2026

**Historical example.** This uses the three-file policy from [PR #95](https://github.com/coreweave/reference-architecture/pull/95). The current [walkthrough](../README.md) stages a full snapshot. Recollect evidence before using these answers.

This worked example covers the public notebook repair with GLM 5.3 Flash on Serverless Inference, the Post 1 harness and CoreWeave Sandboxes. It combines separate runs. **Observed** applies only to the behavior described. **Partial** identifies evidence and a remaining gap. **Not yet** means the requested proof is missing. See the [questionnaire](template.md) for the full criteria.

## Evidence index

- **A** — Historical check and first model run. The checker caught the redundant install at line 77 and passed after repair. The first model run had 13 calls and no authenticated user field.
- **B** — Authenticated replay. Thirteen calls were allowed and one was blocked. The independent verifier exited 0. Use the session, tool export, provider call comparison and shutdown receipt from this replay.
- **C** — Separate scripted run with the same tool policy. All four checks passed. See [the historical checks](https://github.com/coreweave/reference-architecture/blob/dfbdb2b8774afd00288c407edffff11a6847dece/inference/coding-agent-security-review/task-5/run_checks.py) for the test logic.
- **D** — [Serverless Inference privacy and security](https://docs.coreweave.com/products/inference/serverless/privacy-and-security). Confirm applicability to each deployment.

This draft summarizes the recorded results. The underlying receipts and executable harness need to accompany the review. Suggested follow-up owners are the deployment owner for section 1, runtime owner for section 2, harness owner for section 3 and logging owner for section 4.

## 1. Where does the code go?

| Question | Status | Answer and remaining evidence | Source |
| --- | --- | --- | --- |
| 1.1 Which systems receive source code, prompts, tool arguments or tool results? | Partial | The controller staged the notebook, instructions and checker. File contents flowed back through the controller into GLM requests. The controller kept the patch and audit export. Inventory any transient caches and tracing sinks. | A, B |
| 1.2 What does each system retain, and for how long? | Partial | The worker stopped. The local clone, patch and audit records remained. For directly served models, normal Serverless processing has ZDR for prompts and responses. Usage metadata persists and exceptional diagnostic logs may contain fragments for up to 14 days. Confirm local deletion schedules and optional trace retention. | A, D |
| 1.3 What sensitive content does tracing or observability capture, and what is removed before storage? | Partial | The controller records targets, including command strings, and denial details. These can contain code. Verify trace destinations, redaction rules and a sanitized sample before using private inputs. | B |
| 1.4 Is your data used to train or improve models? | Partial | CoreWeave states that directly served Serverless Inference content is excluded from model training. Confirm the serving route and any separate feedback or trace terms. | D |
| 1.5 Where is data processed, and can processing be restricted to a region? | Not yet | The endpoint alone does not identify the processing region. Obtain routing, storage and failover evidence for the required geography. | A, D |
| 1.6 Who can read each store, and how is that access reviewed? | Not yet | Obtain effective reader and administrator lists and recent access reviews for the repository, logs and retained patches. | B |
| 1.7 How is data kept separate across users, workspaces, sessions and tenants, and what state is shared between runs? | Not yet | Runs used distinct workers. No paired-session test demonstrated isolation of retained state or shared caches. | A, C |

## 2. What can the agent run?

| Question | Status | Answer and remaining evidence | Source |
| --- | --- | --- | --- |
| 2.1 Where do agent-issued commands execute? | Partial | The controller sent approved commands to a disposable CPU worker. Attach the effective mount and privilege configuration for the target environment. | A |
| 2.2 How is that environment created and cleaned up? | Partial | One CPU, 1 GiB and a five-minute maximum lifetime. Independent lookups returned completed. Verify storage disposal before claiming erasure. | A, B, C |
| 2.3 What operates outside the sandbox boundary? | Observed | The controller handled model calls, staging, export and verification. The worker enforced the file and command rules. The verifier inspected a clean copy without executing submitted code. | A, B |
| 2.4 Can the execution environment reach the network? | Observed | Outbound traffic was disabled. The tool rejected curl. A separate worker TCP attempt to one public Forge IPv4 address on port 443 timed out while both controller checks succeeded. Coverage is limited to this destination. | C |
| 2.5 Which credentials are reachable by executing code? | Partial | The tool wrapper cleared the environment. Before clearing, the diagnostic found no standard Git bindings, stores, configuration, checkout metadata or Git executable. No push was attempted. This Git inventory does not establish the absence of other credentials. Check the initial worker environment separately from the checker. | C |
| 2.6 Under what conditions can dependency installation, build hooks or project scripts execute code? | Observed | The command tool accepted only python3 -I -B check.py. The fixed checker parsed the source. The policy provided no command for package installation or running the notebook. | A, C |
| 2.7 Can executing code reach the host or other workloads? | Not yet | A denied read of a sibling file tests the file tool. Host and neighboring workload isolation still require separate runtime evidence and authorized tests. | C |
| 2.8 What stops a run that does not terminate? | Partial | The worker lifetime was capped at 300 seconds and teardown was confirmed. Verify budget limits, cancellation and credential revocation procedures. | A, C |
| 2.9 How are the agent's components obtained, verified and updated? | Partial | Controller revision f68674f and the Task 5 policy digest identify the example. Obtain immutable image and model revisions and the update process. | B, C |

## 3. What can the agent touch?

| Question | Status | Answer and remaining evidence | Source |
| --- | --- | --- | --- |
| 3.1 Which tools are available, and what can each one reach? | Observed | The agent could list, search and read staged files, edit the notebook, request the fixed checker and finish. The worker rejected other commands. | A, B |
| 3.2 Which paths can it read and write? | Observed | Three files were visible. Only the notebook was editable. The file tool refused a known existing file outside the workspace. | A, C |
| 3.3 Which credentials and identities can it use, and what authority do they carry? | Partial | The controller held sandbox and inference credentials. Confirm the grants, expiration, delegation and revocation of each credential separately. | B, C |
| 3.4 Which actions require approval? | Partial | Out-of-policy commands were denied outright. The controller returned a patch for human review. A scoped approval and release workflow still needs evidence. | A, B |
| 3.5 Where is authorization enforced, and who can change it? | Partial | Worker policy lived outside the editable tree and the controller installed it. Document who can change controller code, policy and runtime configuration. | A, C |
| 3.6 What untrusted content can influence the agent's instructions? | Not yet | Repository text and tool results reached the model. The scripted denials did not exercise a model following an untrusted instruction. A controlled demonstration remains open. | A, C |
| 3.7 What happens when the agent attempts an out-of-scope action? | Observed | The replay recorded an unapproved command as blocked. Separate scripted requests for an outside file and pwd were refused. The network probe timed out with positive controls. | B, C |
| 3.8 How are the agent's changes reviewed before they are trusted or released? | Partial | An independent static verifier accepted the exported patch against a clean baseline. Confirm repository review requirements and branch protection separately. | A, B |
| 3.9 Who can start an agent run, and what authority does it inherit? | Partial | The controller identified the Forge credential holder. Confirm which users may launch runs and how delegated authority is constrained. | B |

## 4. What can we prove?

| Question | Status | Answer and remaining evidence | Source |
| --- | --- | --- | --- |
| 4.1 What is recorded for each agent action, including refused ones? | Partial | All 14 tool records matched the replay, including the denial. Records include identity, times, targets and decision, with exit codes for the checker. Attach the policy revision and any approval reference to the export. | B |
| 4.2 Where are the records written? | Observed | The controller wrote session.json and tool-calls.jsonl outside the worker. The worker had no tool for editing the controller directory. | B |
| 4.3 Can the agent modify, delete or suppress the records? | Partial | The controller reconciled 14 ordered calls with the returned tool IDs. A controlled test of alteration, deletion and missing-event detection remains open. | B |
| 4.4 How is each action attributed? | Observed | The controller queried the authenticated Forge viewer before and after the run. All 14 records matched the same principal, run and worker. This identifies the credential holder. | B |
| 4.5 Who can read or change the records, and how long are they kept? | Not yet | Obtain effective access controls and retention settings for the destination. A controller-owned file by itself leaves administrative access and deletion policy open. | B |
| 4.6 How are logging failures detected, and what activity falls outside audit coverage? | Partial | End-of-run reconciliation checks event order and completeness. Verify logging outage behavior and alerts. Tool records do not show every operation inside a process. | B |
| 4.7 Can requests to the model endpoint be tied back to an agent run? | Not yet | Returned tool IDs matched the controller log. Obtain a provider-side request record with caller and request ID and demonstrate the join to a run. | B |
