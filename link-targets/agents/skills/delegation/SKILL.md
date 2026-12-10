---
name: delegation
description: Used to handle subagent dispatch, reuse, handoff, evidence child, and session identity. Select model-specific supplementary materials only when necessary.
---

# Delegation workflow

## Discovery contract

- Host fallback: required

- Positive trigger: Requires dispatch, reuse, handoff, evidence child, role, session or epoch identity decisions.
- Negative trigger: This skill does not apply to short, self-contained tasks that do not involve delegation or session identity.
- Conditional dependency: Resolve, under the necessary conditions, only the model guide that corresponds to the selected delegate model.
- Failure mode: If the required model guide or dependency contract cannot be resolved, the system stops in a fail-safe manner without relying on guesswork.

## Runtime contract

Only when this Skill is discovered, the Guide section below will be applied as a normative contract. Load conditional dependencies only when necessary. If a dependency cannot be resolved, do not guess or silently omit it; stop the work fail-safe.

## Guide

Strictly resolve the loaded Skill entrypoint through every symlink/junction to its existing final file; enumerate its real ancestors whose last two components are `link-targets/agents` and which contain both `AGENTS.md` and `guides/README.md`; require exactly one candidate, with the entrypoint and both sentinels still contained after real-path resolution, and use that candidate's grandparent as the instruction root. Stop on a missing, broken, escaping, malformed, or ambiguous location; never substitute CWD, the work root, `.git`, home defaults, or a machine-specific absolute path. Resolve requested logical paths against this fixed root and verify existence and real-path containment before reading. Fix the work root and Git target from the request and current Git state, independently of the instruction root.

A detailed guide to read before dispatching or reusing subagents.
Supplements `link-targets/agents/AGENTS.md`'s common contract and owns delegation, handoff, and session identity details.

### Delegation decision

- If subagents can be used, delegate to them unless the cost of handover, integration, and verification exceeds the effectiveness of the work.
- Handle short, self-contained tasks, tasks that require frequent user judgment, and tasks whose child-context transfer would be at least as large as the task itself in the root context.
- Do not delegate if the child cannot reach the necessary files, tools, authentication, or execution environment, cannot safely pass on confidential information, or cannot proceed independently.
- The common delegation rules do not redefine the unique workflow of a specific skill such as `zero-base-rewrite`; the contract of the relevant skill takes precedence.
- When using `zero-base-rewrite`, the root fixes the target audience, purpose, output format, scope, approval state, and permitted inputs. Conversation-dependent reconstruction requires verified fresh context regardless of length; inherited-context delegation is insufficient. Apply that skill's freshness, consultation, unavailable-runtime, preservation, and comparison contract. The child receives a self-contained handoff and creates the source snapshot, output, and comparison ledger in dedicated work directories. The root routes narrowly scoped evidence and verifies the actual source, output, ledger, and differences before acceptance. Conversation-independent cases may run in the root when isolation provides no meaningful benefit.

### Handoff and permissions

- The handoff should include the purpose, target, exclusion, constraints, completion conditions, verification method, and conditions for stopping and confirming when the estimate is exceeded, so that it can be performed without implicit assumptions from the conversation.
- Prefer a fresh context with a self-contained handoff for general delegation. For Advisor iterative confirmation, prefer parent inheritance when the host can honor the applicable selections; declare it as iterative confirmation, not independent evidence. Never inherit the parent conversation where the role requires independence. If inheritance is unavailable, lost, unreliable, or conflicts with explicit model/effort selections, use a self-contained fresh fallback with those selections and record the limitation; freshness alone does not establish an independent review. If the required selections or independence cannot be honored, stop the affected review and report it.
- Do not extend the authority, scope of approval, or external operation authority passed to the delegatee. The applicable edit gate is “Scope confirmation before file changes” in `link-targets/agents/AGENTS.md`. Only read-only work may be delegated until that section's applicable requirements are satisfied, including explicit user approval wherever that section or another applicable instruction requires it.
- Do not run work specified as "one by one" or "in order" in parallel. In the shared work tree, only one person is responsible for editing each file, and root will not edit the same range until the person in charge is completed.
- Do not create, select, move, or delete a worktree at the discretion of the delegate. If a separate working directory is required, check user approval and repository-specific operations first.

### Role and model

- For all delegated roles, including ordinary workers, subagents, and Advisor, resolve model and reasoning effort independently from applicable external selections, such as user or parent instructions, the task's settings, and runtime configuration, following normal instruction precedence. These shared instructions supply no fixed model, effort, or cost-based selection, except the worker-model selection below.
- Worker-model selection: for a worker doing mechanical or fully specified work whose result the delegating agent verifies itself, such as fixed-procedure edits, searches, formatting, or log extraction, the delegating agent may, at creation, replace a field that would otherwise only be inherited from the primary chat or left to the runtime's general default. A user, parent, or task instruction, an agent definition, or a configured default specific to delegated agents counts as a selection and is not replaced. Do not apply it to judgment roles (Advisor, Reviewer, Respondent, plan design), to Workers and spot reviewers under `codex-orchestration`, whose settings come from that Skill, or to work whose correctness the delegating agent cannot verify. For a Claude Code subagent, select a lower-cost model through the `model` field and leave reasoning effort to the other rules here. For a Codex CLI worker, take the `default_subagent_model` and `default_subagent_reasoning_effort` values from the `[agents]` table of the Codex home's `config.toml` that the child inherits, and pass each value only for a field not otherwise selected, as `-m` or `-c model_reasoning_effort` respectively; pass nothing for an absent value. Report each selection with its reason, and redo the work without this selection when the result is insufficient.
- At creation, pass explicitly selected values using the runtime's corresponding fields (`model` and `thinking` for task creation, or `model` and `reasoning_effort` for subagent spawning). For each unspecified field, apply the worker-model selection when it applies; otherwise inherit the current settings when supported; otherwise omit it and use the runtime's default. At continuation, pass only applicable explicit selections and leave other existing settings unchanged. Do not change the primary chat's externally selected settings as part of delegation.
- When explicit selections require overrides, choose a supported context fork that permits them, such as `fork_turns="none"` with a self-contained request. Inheritance modes such as `fork_turns="all"` may be used when they honor the applicable selections. If the runtime cannot honor a requested model or effort, report the limitation instead of silently substituting or inheriting another value.
- Preserve judgment-role responsibilities and independence separately from model selection. Before dispatch, check any fixed settings in a role definition against applicable external selections; a role name is not a reason to override those selections. If the requested role cannot honor them, report the limitation instead of silently replacing the role or settings. Advisor has no model or effort default in this skill.
- If an agent definition prohibits automatic startup, the agent definition takes precedence over general delegation defaults.
- Apply the same external-selection and inheritance rules to other roles and products. If model-specific adjustments to a handoff or result assessment are needed, the caller reads the corresponding references below.

### Caller-side model references

These references belong to the delegation caller. Read only the mapped references when adapting a handoff or assessing results for an already selected model requires model-specific guidance. They do not select models or reasoning effort, define child policy, or change the common contract or role/skill-specific contracts. Do not automatically load them in the child or copy them wholesale into a handoff; incorporate only relevant task framing within the existing scope.

| Selection model | Family guide | Variant guide |
| --- | --- | --- |
| `gpt-6-astra` | [GPT-6](references/model-guides/model-gpt-6.md) | [Astra](references/model-guides/model-astra.md) |
| `gpt-6-sol` | [GPT-6](references/model-guides/model-gpt-6.md) | [Sol](references/model-guides/model-sol.md) |
| `gpt-6.1-sol` | [GPT-6](references/model-guides/model-gpt-6.md) | [Sol](references/model-guides/model-sol.md) |
| `gpt-6-luna` | [GPT-6](references/model-guides/model-gpt-6.md) | [Luna](references/model-guides/model-luna.md) |
| `gpt-5.6` | [GPT-5.6](references/model-guides/model-gpt-5.6.md) | — |
| `gpt-5.6-sol` | [GPT-5.6](references/model-guides/model-gpt-5.6.md) | — |
| `gpt-5.6-terra` | [GPT-5.6](references/model-guides/model-gpt-5.6.md) | — |
| `gpt-5.6-luna` | [GPT-5.6](references/model-guides/model-gpt-5.6.md) | — |

For a listed GPT-6 model, the caller reads both the family and variant references when needed. Sol 6 and 6.1 intentionally share references; exact capability differences stay in the Sol metadata. Sharing guidance does not establish identical behavior. Variant names do not imply future family mappings. For an unlisted model, do not guess a reference mapping; if a required mapped reference is unavailable, apply the Runtime contract's fail-safe stop to the work that depends on it and report it. Do not dispatch with a required adjustment silently omitted.

### Validation of results

- Instead of treating the child's report as evidence of fact, root checks the actual differences, target files, logs, and verification results.
- Even if a child makes a change, the root verifies that the change does not exceed the approved target, operation, or scope. External operations, disclosure, and permission changes are not performed solely on the child's judgment.
- A child that stopped on a turn, call, or budget cap, context exhaustion, or a usage or rate limit has not completed. Record it as incomplete with the results obtained so far, the remaining work, and the resume conditions, and do not treat its partial report as a completed result.

### Session identity and reuse

- The reuse unit is `engagement_id`, which represents one explicit decision, and the key is `(root_session_id, engagement_id, role)`. A different decision is a separate engagement even if the root is the same.
- Root owns engagement, target epoch, reusability, and shared ledger. The initiator is only responsible for resolving, restarting, creating a new handle, reason for failure, and returning the effective handle. Roles including Advisor, Reviewer, and Respondent do not change handle management.
- Serialize dispatches for the same engagement and role. The same handle is used only when the runtime indicates a successful restart with the same target/epoch. Restart failures and epoch changes are recorded in the ledger, and old decisions are not reused.
- For `zero-base-rewrite`, successful session restart is also subject to that skill's permitted-input boundary. Reuse only for continuation of the same reconstruction with verified isolation; record material consultations and boundary checks. Prior unrelated history or prohibited consultation history invalidates freshness, even if target/epoch and handle still match. Apply the skill's fresh-restart or stop-for-confirmation procedure without promoting contaminated output to an authoritative source.
- The root ID, engagement ID, role, ledger version, target identity, and epoch identity are passed to the Advisor, Reviewer, and Respondent. When the epoch is changed, the reuse status of the old judgment is re-verified from the actual item.
- Reviewer, Respondent, and Advisor have independent contexts for each role and do not share each other's handles. Advisor output is sourced advice and does not represent root's final decision-making.
- Keep Advisor iterative-confirmation and independent-review engagements/handles separate. A new independent review starts fresh without parent implementation reasoning; do not resume an iterative handle as an independent reviewer. An iterative confirmation may start from parent context, but its inherited knowledge is background and its result is bound to the newly fixed target/epoch. Record review kind, requested/observed context mode, handle and effective model/effort when observable; mark unsupported or unobservable fields explicitly. Across an epoch change create a new engagement with a new fixed request, rather than resuming the old handle. Do not import obsolete packets or verdicts as current evidence.
- If the revision changes, the coordinator records `review_delta_classification` and the complete manifest/hash of source/destination in the ledger. `REVIEW_PRESERVING` can also inherit only by referring to the Advisor evidence of `CLEAR` linked to the source revision as an append-only edge; do not reattach the source verdict to the destination.
- Packet, child context, and Reviewer/Respondent judgment are revision-bound and do not automatically inherit even in preserving. If the ledger cannot be verified in the current execution context, the edge or hash is missing, or the source verdict is other than `CLEAR`, do not reuse and re-dispatch the required role at the destination revision.

### Evidence child

- As a general rule, delegate substantive exploration, specification/behavior/dependency confirmation, reproduction, and evidence collection to the read-only `scount` Evidence child, applying the delegation-necessity criteria above. Reviewer and Respondent may verify the subject directly when required for independence.
- `scount` must not modify files, workspaces, or ledgers; spawn child agents; escalate privileges; perform external changes or sends; or finalize judgments or review states.
- The packet includes the fixed request, source, version or source hash, confirmation method, evidence that could not be obtained, and uncertainty. The root verifies the packet's target and epoch against the actual evidence before accepting it.
- Reuse the child context only when the runtime indicates success in restarting the same target/epoch. If the target or epoch changes, the packet, context, and judgment will be invalidated, and automatic transport and automatic retry will not be performed.
- When performing preserving inheritance, the source evidence id, source/destination revision, delta manifest/hash, classification reason, and verification results are recorded as edges and separated from the packet reuse conditions. Successful restart of runtime alone is not grounds for reusing revision-bound packet/context/judgment.
- If a judgment role returns `NEEDS_EVIDENCE`, root fixes the request, permission range, budget, and termination conditions and re-dispatches the evidence acquisition. If matching is not possible, maintain `NEEDS_EVIDENCE` or gate `BLOCKED`.

<!-- reference-kind: policy-precedence; target: link-targets/agents/AGENTS.md -->
