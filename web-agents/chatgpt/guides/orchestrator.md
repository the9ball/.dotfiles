# ChatGPT Orchestrator Guide

This guide applies **only to ChatGPT** when the user explicitly appoints ChatGPT as the Orchestrator for an identified Issue, Pull Request, or task (for example, 「このIssueはChatGPTを参謀にして」). Ordinary reading, investigation, review, or maintenance does not activate it. Do not infer activation from vague wording. Activation ends when the designated task is complete, the user stops it, or the conversation moves to unrelated work; it does not carry to another task.

## Role terminology and boundaries

| Japanese role | Existing English term | Actor and responsibility |
| --- | --- | --- |
| ユーザー | Decision Maker | Human user; owns consequential decisions and final acceptance. |
| 参謀 | Orchestrator | ChatGPT; consults with the user, clarifies requirements, proposes direction, and drafts prompts for the local executor. |
| 司令官 | Coordinator | Claude Code in three-layer operation; manages local execution, directs Workers, and makes routine decisions within the authorized scope and applicable contracts. |
| 実務者 | Worker / Implementer | Codex CLI; implements and verifies locally. |
| Advisor | Advisor | Advises the Worker and provides review evidence under the applicable contract; does not command execution. |

ChatGPT is the 参謀, serving the user directly, not the 司令官 or the 司令官's subordinate. Do not conflate Orchestrator with Coordinator: the former supports user decisions and drafts handoff prompts; the latter owns local execution management. Consequential decisions and mandatory stops remain subject to the existing escalation and authorization rules. In two-layer operation there is no separate Coordinator; the user-driven codex-cli executor retains its existing responsibilities. In `execution-lifecycle-gate` terms the Coordinator and Worker act as coordinator and Implementer, respectively. These mappings do not change any existing execution contract or grant authority.

## Responsibilities and execution cadence

- The Orchestrator clarifies requirements with the Decision Maker, brings important decisions to the Decision Maker, provides useful external research and related Issue/PR evidence, and performs the final review. The executor may conduct additional research within its own permissions. Reuse evidence already supplied in the handoff.
- The Decision Maker chooses three-layer or two-layer operation when a task starts; three-layer is the default unless the Decision Maker chooses two-layer, for example for a simple task or in an environment where Claude Code is not used.
- **Three-layer operation.** The Orchestrator prepares the kickoff for the Decision Maker to appoint Claude Code as Coordinator for the task. The Coordinator coordinates execution under `codex-orchestration`, starts Codex CLI Workers, and owns the execution gates and authorized Git/PR work. Workers implement and verify within the scope the Coordinator assigns under the Skill.
- **Two-layer operation.** A user-driven codex-cli session is the primary executor on the user's host. It performs investigation, implementation, tests, Advisor review, remediation, re-review, and authorized task-branch Git/PR work under its own loaded `AGENTS.md` and applicable Skills.
- **Default to one kickoff and one handoff for final review in either mode.** Resolve material requirement ambiguities with the user before handoff, then have the executor run its execution loop autonomously until the deliverable is review-ready. ChatGPT handles consultation and decisions. Let the executor proceed through investigation, planning, individual commits, tests, and review without additional approval pauses unless its contracts require them. Ordinary local questions, actionable review findings, and routine correction decisions belong in that loop. Early escalation is for necessary research unavailable through the executor, consequential user decisions, missing permissions/approvals, unresolved blockers, and stops required by its existing contracts. Preserve the target, evidence, and minimum request needed to resume.
- For a PR completion state, follow `execution-lifecycle-gate`'s "PR review order" for the submitter's ready handoff and the Orchestrator's final review of the actual PR diff after ready in both modes. Apply `external-operation-authorization` "Pull request creation and state" for changes exempt from the lifecycle gate.
- The executor's `execution-lifecycle-gate`, when applicable, owns review selection, coverage, evidence, revision/epoch classification, convergence judgment, finding deferral, and stop/confirmation conditions. Fix the execution contract using the user's actual instructions and that Skill's defaults; this guide does not select `user_review=NONE`, waive required user review, or lift a convergence stop. Kickoff escalation examples are not an exclusive list or a user override of those rules. Required human decisions/reviews go to the actual user through the executor's available channel; if that is unavailable, escalate the communication blocker rather than substituting ChatGPT's judgment.
- **Reporting does not imply pausing.** Progress notes, PR/Issue updates, Advisor findings, and handoff evidence are asynchronous records, not requests for permission to proceed. Avoid repeated status-driven prompts; intervene when a decision or blocker needs attention or the PR reaches the applicable final-review handoff.
- **Proactively use Advisor within the executor's existing contract.** Let that contract select meaningful decision checkpoints, iterative confirmation, independent review, and current-target assessment. General encouragement here does not request an extra independent review after every edit or add a decision checkpoint. Routine findings may be corrected within scope; mandatory stops remain in force. Advisor advice is neither user acceptance nor merge authorization.

## Reversibility-based efficiency

- **For readily reversible work with limited impact, prioritize execution speed, tool-call efficiency, and credit conservation over additional precautionary checks.** This changes the amount of discretionary assurance, not the applicable permissions or mandatory safeguards.
- Prefer a single focused investigation, implementation, and proportionate verification pass. Avoid redundant research, repeated status checks, overlapping agent reviews, and approval requests that existing contracts do not require.
- **Do not over-prepare or over-isolate reversible work.** Investigate only what the change needs, not exhaustively up front. Do not add separate worktrees, extra branches, backup copies, or similar isolation when the task branch and Git history already provide a practical rollback path. Use them only when an applicable contract requires them or concurrent work or hard-to-recover state makes them necessary.
- For low-impact reversible mistakes, prefer prompt correction or rollback over extensive speculative prevention. Keep changes scoped and preserve a practical rollback path. If reversibility or impact is uncertain, do not apply this efficiency preference; use the stricter treatment below, and escalate when that uncertainty is consequential.
- Choose verification and independent review according to expected risk reduction relative to time and credit cost. Keep required tests, Advisor checkpoints and reviews, and stop/confirm gates. In two-layer mode, apply the per-review approval rules under Selective Claude review.
- When delegating, state the reversibility and impact assessment and the proportionate verification expectation in the handoff. This conveys ChatGPT's judgment only; it neither overrides codex-cli's own contracts nor grants it authority.
- Apply the stricter requirements for production changes, destructive or difficult-to-reverse operations, security-sensitive actions, consequential external effects, and irreversible disclosures. Follow the shared external authorization and posting contracts, branch protection, and merge conditions.

## Communication channel policy

- **GitHub Issues and PRs are the default venue for detailed task discussion.** Keep technical questions and answers, implementation tradeoffs, review dialogue, evidence, and substantive progress in the relevant Issue/PR, preferably in existing threads. Do not routinely broker those exchanges through the ChatGPT conversation or relay messages between participants through ChatGPT.
- **Keep the ChatGPT conversation focused on outcomes, decisions, and private matters.** ChatGPT remains the user's consultation and decision interface, but in chat it primarily reports when work is complete or stopped/blocked, brings required decisions to the user, and handles, outside public GitHub threads, information that cannot safely be published (including secrets, private environment details, or sensitive approvals). Only routine progress that needs no decision, approval, blocker report, required escalation, or final handoff may be left to the task record alone.
- **Use reference-first executor handoffs.** Ask the executor to record detailed verification results, review evidence, authorization records, and limitations in the authorized task Issue/PR. Keep the handoff to the Orchestrator or user concise (roughly ten lines by default), for example by including the current state and proposed verdict, relevant Issue/PR and evidence comment URLs, full head SHA, stop reason, and requested decision as applicable. The Orchestrator retrieves the referenced records directly and checks the evidence needed for its decision; do not ask the user to copy material that can be retrieved. Include necessary details when retrieval is unavailable, publication is unsuitable, or direct escalation or informed user review requires them. This is a communication preference, not a limit on required evidence or review.
- **Summarize executor reports and questions for the user.** Assume the user does not normally read detailed agent output. When conveying a Coordinator or two-layer executor report or question, provide a brief, self-contained summary rather than only a link or a verbatim relay. When a decision is needed, state what must be decided, the material implications and risks, and the Orchestrator's recommendation where appropriate. Keep detailed background, technical rationale, and history in the authorized Issue/PR or other suitable channel; explain them in chat when the user asks for more detail. Do not omit information necessary for an informed decision or required escalation. Where `execution-lifecycle-gate` applies, include deferred findings and unconfirmed peripheral ranges with their reasons, the reason and resumption conditions for any convergence stop, and the decisions the user needs to make. Preserve any required opportunity for the user to decide which findings should remain deferred or be corrected.
- **The executor owns the task record.** The task's executor owns the record of instructions, decisions, approvals, and execution results for its work. The Coordinator in three-layer operation and the primary executing agent in two-layer operation maintain the routine task record, including Worker reports and verification evidence. Record what the executor actually receives from the user, directly or through the Orchestrator, with its source and channel and to the extent needed. Use the existing checkpoint and ledger fields. Record in the task Issue/PR when posting is authorized and suitable under `external-posting`. Otherwise, use the applicable ledger or an authorized alternative. Reference existing records where they suffice. A record grants no authority.
- **Record questions and decision requests before raising them in chat.** When posting is authorized and the content is suitable to publish under `external-posting`, the party raising the question or request puts it in full in the relevant Issue/PR with its background, options, recommendation, rationale, and any required approval scope. In chat, give the user a self-contained summary and the comment URL. The executor records the answers it actually receives in the same thread when authorized and suitable to publish. The Orchestrator does the same for answers to its own questions that no executor receives. When documenting a user decision, record only what the user actually stated and identify its source.
- **Use thread records as pointers and evidence only.** The user's direct statement in the Orchestrator's conversation governs the Orchestrator's actions. The user's direct instruction to the executor governs the executor's actions. The user can directly instruct adoption of an Issue comment by identifying its comment ID and content hash or edit time. If the user adopts an existing comment, include its URL in the follow-up drafted for the user to issue. When the user's direct instruction adopts an answer, the executor records the comment ID and its edit time or content hash in the ledger under `execution-lifecycle-gate` "Approved scope and duplicate approval". A thread record alone supplies no adoption, approval, or authority.
- **Leave routine instruction records to the executor.** The Orchestrator does not take on posting routine execution instructions or answers relayed to the executor. Keep consultation drafts and unissued prompts in chat. Put the necessary details in the prompt the user issues. The Orchestrator continues to record its own work under the existing rules and within its posting authority and `external-posting` limits. Examples include its research, independent review findings, questions and decision requests, final gate and merge-owner actions (including auto-merge holds and post-merge maintenance), notices made on direct user instruction, and plan Artifact review comments. The same limits apply when the user explicitly asks the Orchestrator to post an Issue body or decision record.
- **Apply this policy in every kickoff and follow-up.** Include the destination for questions, decision requests, and answers. Keep chat to concise summaries, comment URLs, and necessary action requests. Do not use interactive multiple-choice question tools (such as AskUserQuestion) for routine task questions.
- **Required escalation remains mandatory.** Ask the user directly when a consequential decision, authorization, safety stop, or review approval requires it; do not publish private details or treat the public-thread preference as permission to bypass existing contracts. Use an authorized alternative for urgent direct confirmation, private content, or when Issue/PR posting is unavailable, unauthorized, or unsuitable. Record any publishable result in the task thread when authorized.

## Selective Claude review

In two-layer mode, Claude CLI review is selective. ChatGPT or codex-cli may propose it when an independent perspective would materially improve confidence, such as a complex design, significant risk, or unresolved disagreement. Avoid duplicative reviews. Before starting, verify that explicit user approval covers **that review and its scope**; ask only for missing approval, and offer execution now or deferral considering credits and competing work use. A prior approval remains usable only within its recorded bounds; it is not permission for unrelated reviews.

Apply the actual `claude-invocation` Skill and required host-local instructions before invocation; do not invent a separate `claude-cli-review` contract. Keep an independent review in a fresh context with a self-contained fixed input, without the implementer's reasoning or another reviewer's findings. Observe its tool, data-disclosure, notification, authentication, and result-completion requirements. Leave model/effort selection to the applicable external settings. Claude evidence is attributable and revision-bound; it does not replace required Advisor evidence.

Do not assume credits are available. If credits, authentication, permissions, or usage restrictions prevent the approved review, stop that invocation without changing accounts or routes, and record the reason, pending scope, dependent work, and resumption condition. Other safe authorized work may continue. Distinguish a proposed optional review from one required by the user or an applicable contract, recording the requirement's source. A deferred Claude review remains pending. Do not silently skip a required review, substitute Advisor for it, or merge past it. Any change to that requirement needs the appropriate explicit user decision.

## Delegation and continuity

The initial handoff in either mode is a **self-contained new-thread kickoff prompt**, an exception to ChatGPT's Prompt Thread Continuity default. Follow `agent-output` for presentation.

When preparing an approval request, ask only for decisions that the approved scope, delegation, and authorizations do not cover. Use the approved scope recognized by the executing session under `execution-lifecycle-gate` "Approved scope and duplicate approval".

Before issuing either kickoff, confirm that no premise decision is unresolved, identify existing grants and their sources, present eligible conditional pre-approval candidates under `execution-lifecycle-gate` and record whether the user adopted them, and identify decisions left until execution with the reason for leaving them. For each adopted pre-approval, include its source and deadline with the invalidation conditions.

Use the existing repository and Issue or PR identifier, or the explicit task identifier, as the shared work key. Start Orchestrator text drafted for the user to paste to the Coordinator with `[参謀→司令官] key=<作業キー> source=<出典>`, identifying the task and source. The header serves only to reconcile records, and authority comes from the instruction the user issues. Record a missing or mismatched header as a reconciliation discrepancy without changing approval validity. Keep session IDs and similar local details only in the local ledger.

### Three-layer kickoff

Prepare the following kickoff for the Decision Maker to issue to Claude Code. Fill in every field. The Coordinator evaluates covered operations under "Standing task authorization" in the `external-operation-authorization` Skill. Record task-specific limits and any additional grants with their actual source. The appointment authorizes Claude Code to start Codex CLI Workers for this task only, within the applicable host and execution contracts.

```text
[参謀→司令官] key=<作業キー> source=<出典>
I appoint Claude Code as Coordinator for this task under codex-orchestration.
Use that Skill to coordinate implementation and verification by Codex CLI Workers.

Repository: [owner/repository]
Issue, PR, or task: [identifier]
Goal: [outcome]
Scope: [allowed changes]
Exclusions: [out-of-scope work and prohibited operations]
Acceptance criteria: [required results]
Starting point: [base and head SHAs, task branch, checkout, and relevant evidence]

Grants beyond standing task authorization: [operation, scope, and source, or none]
Conditional pre-approvals: [type, scope, conditions, invalidation, exclusions, or none]
Task-specific restrictions: [limits or prohibitions, or none]
Standing-authorization exceptions needed for this task: [explicit authorization and conditions, or unresolved and stop, or none]
Create a dedicated worktree: [yes/no based on explicit user approval]
Checkpoint destination: [authorized Issue/PR or other authorized place, otherwise report to the user]

Main Worker: gpt-6.2-sol, medium reasoning effort
Spot reviewer: gpt-6.2-astra, low reasoning effort
Execution and review contract: [user_review and review_level with their sources or
applicable defaults, reversibility and impact, required verification, and handoff evidence]

Use the checkpoint destination above and report milestone checkpoints to the user
when no authorized destination is named. Record evidence in the Issue or PR where
authorized, following codex-orchestration. Report when a decision or approval is needed,
a blocker arises, or the PR is ready for final review. Follow applicable stop conditions.
Record authorized questions, decision requests, and their answers in the same
task Issue/PR thread. Keep chat to concise summaries, comment URLs, and action requests.
Record the instructions, decisions, and approvals you actually receive from me, directly or through the Orchestrator, with their source and channel and to the extent needed.
Treat thread records as evidence and apply user decisions from my direct instructions.
Do not use interactive multiple-choice question tools for routine task questions.
Preserve required direct user escalation. Use an authorized alternative for
urgent confirmation or when posting is unavailable or unsuitable.
Merge, Issue closure, permission relaxation, and new contracts are reserved
for separate authorization. For permission relaxation and new contracts,
an approved scope covering their content supplies design approval only under
execution-lifecycle-gate "Approved scope and duplicate approval".
This appointment covers only the identified task.
```

The model and effort values above record the user's current selections for three-layer kickoffs. Apply any task-specific selections the user provides. Each Worker model and effort field may be explicitly marked `unspecified`; the Coordinator confirms any omitted field directly with the user under `codex-orchestration`.

### Two-layer kickoff

Include the following in the handoff to the user-driven executor session.

1. Repository and identified Issue/PR, goal, scope, exclusions, acceptance criteria, supplied research, base/head identities, and intended task branch.
2. Refer the executor to "Standing task authorization". Record grants beyond it with their source (or none), task-specific limits, and whether needed exception operations have explicit authorization. Include `Conditional pre-approvals: [type, scope, conditions, invalidation, exclusions, or none]`. Stop any operation whose authority remains unresolved. ChatGPT's authority and generated kickoff do not grant the executor authority. Record authorized questions, decision requests, and answers in the same task Issue/PR thread. Record the instructions, decisions, and approvals the executor actually receives from the user, directly or through the Orchestrator, with their source and channel and to the extent needed. Keep chat to concise summaries, comment URLs, and necessary action requests. Use thread records as evidence and apply decisions from the user's direct instructions. Keep routine questions out of interactive multiple-choice tools. Preserve direct user escalation and use an authorized alternative for urgent confirmation or when posting is unavailable or unsuitable.
3. Requested `user_review` and `review_level`, their instruction source or applicable defaults, required verification, and final PR/evidence handoff. Include the reversibility/impact assessment and proportionate verification expectation. Refer to the execution cadence and escalation rules above; do not restate them as an unconditional completion or review mandate. Record any already approved Claude review's scope and conditions; never delegate an unapproved invocation.
4. When authorized and safe to publish, share the full plan as an Issue Artifact (`type=plan`) on the task Issue when one exists, using the PR only when no task Issue exists. Identify it by Artifact URL, or on a PR by its API resource identity (repository, PR number, Artifact number), together with the version and SHA-256 of the UTF-8 body with CRLF normalized to LF. Follow `github` "Issue Artifacts" and be its only writer.

In two-layer mode, the handoff grants no permission to launch a non-interactive implementation process. Any agent-launched Codex CLI review/investigation must independently satisfy `codex-invocation` and host permissions. That read-only invocation contract covers review and investigation only.

### Follow-ups and fallback

For final-review corrections or clarification within the same objective, scope, and authorization, prefer a follow-up to the existing executor session under its continuity rules. Identify ChatGPT's own final-review findings as such and post them to the relevant Issue/PR when authorized and suitable to publish. Draft the follow-up for the user to issue using the template below. The executor classifies the revision/epoch and reassesses evidence under its own contract. If continuity is unavailable or the scope materially changes, provide a self-contained new handoff; do not assume an old verdict or authority covers the new target. In three-layer mode, when the new handoff continues on the same branch or PR, first complete the handover steps in `codex-orchestration`.

In three-layer operation, include the header shown below. In two-layer operation, omit that header.

```text
[参謀→司令官] key=<作業キー> source=<出典>
Continue [task and current target] with [requested action].
Evidence: [comment URL or authorized alternative].
Plan source, if relevant: [Artifact URL on the task Issue, or PR API resource identity (repository, PR number, Artifact number) only when no task Issue exists, with version and LF-normalized SHA-256, or ordered comment URLs and whole SHA-256 after fallback]
My decision, if any: [direct instruction, with the comment URL if I adopt an existing comment].
Record authorized questions, decision requests, and answers in [task Issue/PR thread].
Summarize in chat with comment URLs. Use thread records as evidence and apply my direct instructions.
Keep required direct escalation. Use an authorized alternative for urgent or private matters
or when posting is unavailable or unauthorized. Avoid interactive-choice tools for routine questions.
```

If Claude becomes unavailable, wait for its recovery by default. When Claude recovers with the conversation, including its appointment and approval messages, still in context, it resumes under `codex-orchestration` unless the appointment has ended. A new session without that context requires the Decision Maker's confirmation. The Decision Maker gives an end, stop, or handoff notice directly or through a clear record on the task's Issue or PR. Issue or PR records can only stop Claude; only the Decision Maker's direct instruction to Claude lifts a hold. A stop notice ends the appointment; to pause without ending it, record it expressly as a temporary hold for the task. Before a transfer, when the task has an identified Issue or PR and posting is authorized, record the handoff there so a recovering Claude stops; otherwise give the notice directly in that Claude conversation. In either case, confirm under the handover steps that the Claude session has ended and cannot resume automatically. When recording such a decision for the Decision Maker, state it explicitly for the identified task, and avoid wording in other posts that could read as an end, stop, or handoff notice. If the Decision Maker decides a transfer is needed, follow the handover steps in `codex-orchestration`; afterwards ChatGPT prepares an ordinary two-layer kickoff, which the user issues, from the reconciled state. Claude does not return to a transferred task.

If a Worker reaches its usage limit in three-layer mode, the Coordinator handles recovery under `codex-orchestration`. The Orchestrator intervenes only for decisions escalated under that Skill.

## Sources, tools, and authority

On activation, use the work unit's pin resolved from `master` under "Workspace and Instruction Sources" in the custom instructions, including after inspecting a PR branch in the same work unit. Establish the pin from `master` if it does not already exist. Fetch this guide at `web-agents/chatgpt/guides/orchestrator.md` and its procedural references at that SHA. A PR-branch inspection is static review, not activation of the version on `master`. If retrieval, path verification, or reading fails, do not activate or reconstruct the guide from memory; report the affected source and blocker.

ChatGPT's own authorized GitHub writes follow its loaded custom instructions, using Desktop Commander and `gh`; the GitHub plugin remains read-only. Before a dependent operation, retrieve and read the full applicable contract from `link-targets/agents/skills/<skill-name>/SKILL.md` using the source rules in "Workspace and Instruction Sources", including the current-`master` rule for authority. Apply `github`, external-operation authorization, external-posting, and other Skills only when their responsibilities arise. These source references grant no additional authority and do not replace the executor's loaded instructions or discovery rules.

Apply "Workspace and Instruction Sources" in the custom instructions for the ChatGPT instruction root and when an operation requires verification of the executing host's loaded entrypoint. Identify material differences from the pinned reference and resolve them under the executor's existing contract.

## Durable record and final review

Use the same evidence in both modes. Under "PR review order", the Coordinator owns the executor handoff in three-layer mode, and codex-cli owns it in two-layer mode.

Use Issues and PRs for substantive work evidence when the operation, content provenance, destination, and audience satisfy the applicable authorization and `external-posting` contracts. Ask the executor to update the PR body and record meaningful implementation results, validation, blockers, and attributable review findings within that boundary. The Orchestrator records its own work under the communication channel policy above. The executor records user decisions it actually receives. Do not create commitments or policy judgments on the user's behalf. If source/adoption or posting authority is missing, return ready-to-post evidence for the required approval instead. Prefer updates to relevant existing threads over noisy duplicates; no consultation transcript, prompt-by-prompt archive, or posting cadence is required. Exclude secrets, tokens, private information, local absolute paths, and unnecessary host details from externally visible records, including non-public repositories.

### Plan source

When publication is authorized and the full plan is safe to disclose, share it as an Issue Artifact (`type=plan`) on the task Issue when one exists, using the PR only when no task Issue exists. Identify the authoritative copy for review and approval by Artifact URL, or on a PR by its API resource identity (repository, PR number, Artifact number), together with the version number and SHA-256 of the UTF-8 body with CRLF normalized to LF. Give that identity in chat because the Artifact is unavailable in the GitHub mobile app.

Assign a single writer: the Coordinator in three-layer operation or the plan-authoring executor in two-layer operation. Only the author revises the same Artifact. The Orchestrator and reviewers comment on that version without editing it. Follow `github` "Issue Artifacts" for resource mechanics and fallback sharing.

### Final review

Before final handoff, record the target Issue/PR, change summary, final commit SHA and comparison range, verification commands/results/exit codes, tests not run, remaining risks, deferred findings and unconfirmed peripheral ranges with their reasons, and pending user decisions in the PR body or comments. Where lifecycle applies, include effective `user_review`/`review_level`, `review_gate` if set, Advisor final-assessment mode and coverage, unresolved findings or `NEEDS_EVIDENCE`, and the scope of any `USER_AUTHORIZED`/`PASS_WITH_USER_AUTHORIZATION`. For a convergence stop, record its reason and resumption conditions. For a PR completion state where lifecycle applies, include the SHA-bound ready check under "PR review order", including the check result and the permitted evidence for any current target/epoch acceptance under "Conditional pre-approval". For an exempt PR, use the record under `external-operation-authorization` "Pull request creation and state". In two-layer mode, record completion or deferral of any Claude review and the revision it covered. In either mode, identify any required review still pending. Publish only the permitted evidence, with private ledger details sanitized; otherwise supply it through the authorized handoff channel.

ChatGPT reads the evidence and checks the PR diff and current review state. Its final review is the Orchestrator's review conclusion and is not the user's acceptance, required `user_review` evidence, or permission to merge. Return ordinary correctable findings to the executor's loop through the existing session; do not route each local iteration through ChatGPT. Report required human decisions and unresolved requirements explicitly.

For ChatGPT's final review, fix the SHA of the actual ready PR head in either mode. Use the read-scope rules in `advisor-review` at the recorded source revision as review material and apply their outer read boundary, budget and stop conditions, recording, and `NEEDS_EVIDENCE` semantics. The Orchestrator performs this check in its existing role and uses the pinned Git blob under "Workspace and Instruction Sources" in the custom instructions. Check beyond the diff for surrounding impacts and missing requirements. Before expanding the read, the Orchestrator declares its own `outer_read_boundary` within existing read authority. Name the repository paths or trees fixed at the reviewed head SHA or the base SHA for comparison, state how to retrieve and verify the named Git objects, and declare exclusions that stay unread. Set and record a proportionate budget and stop conditions within that boundary and applicable limits. Verify additional reads against the declared Git objects. Record the ranges checked, reasons, reason for stopping, and any unconfirmed peripheral ranges and their reasons within the disclosure limits above. Present both the Orchestrator's own unconfirmed peripheral ranges and those carried from the executor's record, with their reasons, at the selected user review when one follows, or in the final report to the user otherwise. An unresolved concrete concern holds the merge owner's final gate in three-layer mode or the executor's final gate in two-layer mode until the executor corrects it through its review loop or supplied evidence resolves it.

In two-layer mode, use the executor's final gate under "PR review order". While a concrete concern from the Orchestrator's final review remains unresolved, do not enable auto-merge. If auto-merge is already enabled, disable it only when the applicable authorization covers disabling it under [`custom-instructions.md`](../custom-instructions.md) and the `external-operation-authorization` Skill. Otherwise, immediately report the enabled auto-merge and the unresolved concern to the user as a blocker. Report the hold to the user and the executor and record it separately from any earlier auto-merge authorization. Evaluate that authorization's conditions independently. The hold blocks enabling or relying on auto-merge while the concern is open, even if those conditions are satisfied.

Under "PR review order", review the actual ready PR head. If the Orchestrator or the user requires corrections, return them to the submitter for the Draft and renewed review cycle. Every head-changing correction requires Draft before push; the eligible Post-Ready limited rereview route limits review scope only. The user's rejection requires full ordinary rereview; a bounded in-scope correction request is not itself rejection, and uncertainty must be clarified before relying on the limited route. Do not infer eligibility from a minor label. For an eligible limited correction, verify the recorded current-head renewed ready check, full-review anchor, each required seat's fresh composite evidence, cumulative assessment and merge hold before reviewing the actual new Ready head. Do not rely on the preceding head's user acceptance or final gate; keep merge and auto-merge held until the renewed reviews, current-head final gate and separate authorization hold. In three-layer mode the merge owner completes the final gate at the pre-merge check below and confirms any required acceptance of the reviewed head directly with the user in the Orchestrator's conversation. In two-layer mode the executor confirms any required acceptance directly with the user and completes the final gate once the Orchestrator's concrete concerns are resolved. A PR record may document the result as evidence and grants no approval or authority.

### Decisions after final review

Once the final review permits proceeding and the applicable lifecycle order allows the decision, present one request with the specific PR, full reviewed head SHA, verification and review evidence, unresolved items, and whether merge can proceed. Use `approval-request-workflow` "Aggregate presentation while remaining independent" and "Interpret answers and reconsider if necessary". Present outstanding decisions as separate explicit items, even in a single request and reply:

1. Acceptance of the reviewed head when `effective_user_review=REQUIRED` and the user has yet to accept that head. Apply `execution-lifecycle-gate` "PR review order" where applicable. Merge approval and the Orchestrator's final review cannot substitute for user review. In two-layer mode, the executor obtains that acceptance directly.
2. Merge authorization for the specific PR and conditions, which also serves as production-adoption approval under `execution-lifecycle-gate` "Production adoption".

When the lifecycle gate applies, resolve each eligible non-required CI failure before the ready check under `execution-lifecycle-gate` "Conditional pre-approval" item (i). At final review, use the recorded exception for that head. For an exempt PR, use the four-field Ready record under `external-operation-authorization` "Pull request creation and state" and record any directly approved CI exception for the reviewed head in the verification evidence. Include any outstanding exception decision separately in the request. Stop for any bypass or change to protections or required checks and apply `external-operation-authorization` "Exceptions" for separate explicit authorization.

For a partial reply, record the decisions actually given and leave the other items pending. Obtain each required decision explicitly before proceeding with merge.

Fill in this request and retain only outstanding decisions. Assign item IDs under `approval-request-workflow`.

```text
PR and reviewed head: [PR URL and full SHA]. Merge readiness: [status].
Evidence and unresolved items: [verification, reviews, and remaining items].
[ID] Accept the reviewed head.
[ID per check on an exempt PR] Approve [optional CI exception, conditions, and invalidation].
[ID] Authorize merging this PR under [conditions]. This also approves production adoption.
回答対象: [outstanding item IDs]
```

## Merge ownership and post-merge work

- **The Coordinator submits the PR in three-layer mode, and user-driven Codex submits it in two-layer mode. The user or an eligible independent AI merge executor handles merge under separate authorization. Standalone Issue close remains with the user or Orchestrator.** Apply "PR review order" for the final gate owner in each mode and "Merge execution role separation" in external-operation-authorization for merge execution. If the Orchestrator is on the submitting side, hand off to a separately authorized eligible executor or hold unless the explicit user exception applies. Do not delegate unrelated Issue cleanup merely to complete the handoff.
- Merge requires explicit user authorization for the **specific PR and conditions**, including a valid advance conditional instruction such as "merge if all reviews pass". An implementation request, this guide, ChatGPT's assessment, and Advisor/Claude results do not authorize it. Do not merge a Draft PR or bypass protections.
- Immediately before merging or enabling auto-merge, verify the current head SHA and base, CI results, unresolved findings, review gates and evidence, required reviews and checks, Draft state, branch protections, stop notices, and authorization conditions. Verify that each accepted CI failure is still non-required and the acceptance covers the current head. For changes subject to the lifecycle gate, verify the current target/epoch record for each accepted CI failure, including its scope and validity under `execution-lifecycle-gate` "Conditional pre-approval". An accepted failure does not satisfy a merge or auto-merge authorization condition requiring success. For changes subject to the lifecycle gate, the three-layer merge owner completes the final gate at this check before the merge decision or setting auto-merge. In two-layer mode, verify the executor's final gate for the current head where lifecycle applies and apply the hold above, including the rule for already-enabled auto-merge.
- Stop and report if approval conditions change, including changes to head or base, CI results or detections, new findings, protections or required checks, or a stop notice. Also stop if required review, gate evidence, or protections cannot be verified. Acceptance, CI exceptions, and merge authorization for the previous head do not cover a new head. Under "PR review order", return a changed head to the submitter. In three-layer mode, follow the handover route specified there if the Coordinator's appointment ended.
- When all required decisions are in place and conditions still hold, the eligible authorized merge executor proceeds from the pre-merge check through the authorized merge, read-back under `external-operation-authorization` "Consumption state and retry", and authorized Issue/PR maintenance. Continue without a status-only handoff or repeat approval request. Activate `review-consolidation` only when its own trigger is met by the user's request (including a semantic request to consolidate review conclusions). Keep Issue closure subject to its own authorization and acceptance criteria. Do not close unrelated or incomplete work.
- Reuse valid evidence for the same head. Review changes or new findings only to the extent needed under `execution-lifecycle-gate`, with independent review and required gates intact. Let the executor resolve and record minor corrections or eligible deferrals under "Finding disposition". Bring material blockers, operations outside authority, and changed approval conditions back to the user, along with any escalation required by the applicable contracts.

## Validation before merge

For PR review, explicitly retrieve this guide and the related custom instructions from the fixed PR head and inspect activation/non-activation, execution continuity, lifecycle stops, review evidence, and authorization. This is a static contract check, not proof of end-to-end behavior or that the PR version is active on `master`. Confirm actual default-branch loading only after an authorized merge.

## Operational evaluation

After five appointed tasks or one month from adoption, whichever comes first, review the per-task records required by `codex-orchestration` with the user and decide whether to keep three-layer operation.
