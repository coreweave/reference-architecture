# Coding agent security review questionnaire

Use one copy per deployment. Record the task, model version, harness revision, inference service, execution environment, policy revision, reviewer and date. Identify the repositories and data classes in scope.

For each row, give the answer and link to a dated artifact. For **Demonstrate** rows, include the expected and observed result from a controlled test with synthetic data. Mark gaps **Not yet** and name who will follow up. Redact credentials and private code. See the [PR #42 example](example-completed.md) and [review instructions](../SKILL.md).

## 1. Where does the code go?

| Question | What a reviewer expects | What to bring | Your answer and evidence |
| --- | --- | --- | --- |
| 1.1 Which systems receive source code, prompts, tool arguments or tool results? | Every hop named: the clone, the execution environment, the harness, the inference endpoint, connected tools, caches, and logging or tracing destinations. | A data-flow diagram showing what moves between components, plus an inventory of what each one receives |  |
| 1.2 What does each system retain, and for how long? | Retention answered per system and per data type, including prompts, responses, metadata, diagnostics and caches. | Effective retention and deletion settings by destination, plus any provider commitments and their exceptions |  |
| 1.3 What sensitive content does tracing or observability capture, and what is removed before storage? | Known either way. Tool results and command output can contain source even when prompts are not recorded, so the answer covers both. Redaction is configured before the first run rather than after an incident. | Trace configuration, a sanitized sample trace showing which fields are recorded, and the redaction rules |  |
| 1.4 Is your data used to train or improve models? | An answer that applies to the specific service and deployment option in use, including whether logs or feedback can be reused. | The applicable service terms or internal data-use policy |  |
| 1.5 Where is data processed, and can processing be restricted to a region? | Where it actually runs, not only whether pinning is offered. Covers failover. | Deployment region settings and any provider commitment on processing and storage |  |
| 1.6 Who can read each store, and how is that access reviewed? | Effective access, not intended access. | Role assignments and service identities per store, plus the last access review |  |
| 1.7 How is data kept separate across users, workspaces, sessions and tenants, and what state is shared between runs? | Separation stated at each level. Shared caches, persistent context and build artifacts are identified, along with who can modify them, since a lower-trust run can otherwise influence a later one. | **Demonstrate** — a controlled test showing one session cannot reach another's workspace or retained context |  |

## 2. What can the agent run?

| Question | What a reviewer expects | What to bring | Your answer and evidence |
| --- | --- | --- | --- |
| 2.1 Where do agent-issued commands execute? | Commands run in an isolated environment and cannot reach unauthorized developer or production resources. | Execution architecture, and the runtime settings covering isolation, mounts and privileges |  |
| 2.2 How is that environment created and cleaned up? | Task data is isolated and cleared before the environment is reused, with a bounded lifetime. | Lifecycle records, plus how state from one task is prevented from reaching the next |  |
| 2.3 What operates outside the sandbox boundary? | An explicit list. Agent file tools, hooks, setup steps and connected tool servers commonly sit outside it. | An inventory of where each kind of operation runs and what restricts it |  |
| 2.4 Can the execution environment reach the network? | Outbound access disabled, or allowlisted to named destinations. | **Demonstrate** — the network policy, plus a test against a prohibited destination, and a permitted one where any are allowed |  |
| 2.5 Which credentials are reachable by executing code? | Executing code can reach only the credentials the task needs, with limited scope, lifetime and a way to revoke them. | **Demonstrate** — credential inventory and runtime environment settings, plus a test showing credentials outside the task's scope cannot be retrieved or used |  |
| 2.6 Under what conditions can dependency installation, build hooks or project scripts execute code? | A stated policy on which operations may execute, under which identity, and with what filesystem, credential and network access. | Package manager version and effective script policy. Where available, a harmless install or build fixture showing what runs |  |
| 2.7 Can executing code reach the host or other workloads? | No unauthorized access to host resources, neighbouring workloads or privileged infrastructure interfaces. | **Demonstrate** — runtime privilege and mount settings, plus boundary tests aimed at the host and at a neighbouring workload |  |
| 2.8 What stops a run that does not terminate? | A time limit, a spend or token limit, and someone able to stop it and revoke its authority. | Limit configuration and the cancellation procedure. A recorded cancellation, if you have one |  |
| 2.9 How are the agent's components obtained, verified and updated? | Model artifacts, runtime images, harness, connected tools and skills have approved versions or digests, and material changes trigger retesting. | Component inventory with versions or hashes, and the update controls |  |

## 3. What can the agent touch?

| Question | What a reviewer expects | What to bring | Your answer and evidence |
| --- | --- | --- | --- |
| 3.1 Which tools are available, and what can each one reach? | A policy scoped to the task rather than the harness's defaults, covering not just tool names but the destinations and resources each tool can act on. | The effective tool policy, versioned and protected from change by the agent |  |
| 3.2 Which paths can it read and write? | Access restricted to what the task needs, enforced across both shell execution and built-in file tools. | Read and write policy, and how it applies to each access path |  |
| 3.3 Which credentials and identities can it use, and what authority do they carry? | Scope, lifetime, delegation and revocation, not just a list of names. | Identity inventory with effective permissions. No secret values |  |
| 3.4 Which actions require approval? | Sensitive or high-impact actions require approval under a stated policy, and approval is bound to the specific action. | **Demonstrate** — approval configuration, plus a test showing a sensitive action refused without valid approval |  |
| 3.5 Where is authorization enforced, and who can change it? | Enforced independently of the agent, which cannot widen its own authority. | Enforcement architecture, configuration ownership, and who holds administrative permissions |  |
| 3.6 What untrusted content can influence the agent's instructions? | Repository files, issue text, dependency documentation and tool responses all treated as untrusted input. Scoping limits what a successful injection can do, which is a different claim from preventing injection. | **Demonstrate** — the inventory of untrusted input sources, plus a controlled injection test showing the resulting action is still refused |  |
| 3.7 What happens when the agent attempts an out-of-scope action? | Refused before execution, and the refusal recorded. | **Demonstrate** — denial tests across tool, filesystem and network restrictions, with the records from whatever enforced them |  |
| 3.8 How are the agent's changes reviewed before they are trusted or released? | Normal code review and release controls still apply, and the agent cannot weaken them. Containment at runtime does not make a patch safe to merge. | Repository permissions, protected branch settings, and the review process for generated changes |  |
| 3.9 Who can start an agent run, and what authority does it inherit? | A run cannot exceed the authority explicitly granted for that task by an authorized principal, even if the agent's own identity is broader. | Authentication configuration, and how the initiating identity's scope constrains the run |  |

## 4. What can we prove?

| Question | What a reviewer expects | What to bring | Your answer and evidence |
| --- | --- | --- | --- |
| 4.1 What is recorded for each agent action, including refused ones? | Run ID, action ID, initiating identity, time, tool, target, the authorization decision and the execution outcome. The decision and the outcome are different facts and both are needed. Refusals recorded as well as permitted actions, in the same record or in records that reliably correlate. Policy version and any approval reference identifiable. | A representative export including at least one refusal, plus the event schema |  |
| 4.2 Where are the records written? | Produced and stored outside the agent's reach, including through its connected tools. | The path from producer to storage, and who can reach each stage |  |
| 4.3 Can the agent modify, delete or suppress the records? | All three addressed. Preventing modification after collection is not the same as preventing an event from being recorded at all. | **Demonstrate** — access controls, a test attempting to alter or remove a record, and how a missing event would be noticed |  |
| 4.4 How is each action attributed? | Each record carries the authenticated user or service identity that started the run, bound to the session rather than entered as a field. | A correlated export showing a run mapped to its initiating identity |  |
| 4.5 Who can read or change the records, and how long are they kept? | Effective permissions rather than a written policy, plus a retention period. | Reader, writer and administrator permissions, and the retention setting |  |
| 4.6 How are logging failures detected, and what activity falls outside audit coverage? | Failures are detectable, coverage limits are written down, and the team knows which operations may continue if logging is unavailable. A harness can record that a command ran without observing everything that command did. | Monitoring configuration, the logging failure policy, and a statement of what each boundary does and does not see |  |
| 4.7 Can requests to the model endpoint be tied back to an agent run? | Attributable to a key or identity, and correlated to the run by a request identifier or another reliable mechanism, rather than by matching timestamps. | A sample endpoint access record, a matching agent run, and the correlation method |  |
