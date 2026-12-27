---
name: implementation-planning
description: Use when creating, updating, and reviewing implementation plans or runbooks. Own plan review boundaries, estimates, stop conditions when estimates are exceeded, and history management.
---

# Implementation planning workflow

## Discovery contract

- Host fallback: required

- Positive trigger: Create, update, and review implementation plans or runbooks.
- Negative trigger: Simply editing work notes or short descriptive text without using the plan's ownership scope.
- Conditional dependency: Maintain the common policy kernel and the execution lifecycle's approval, target, and review contract.
- Failure mode: Stop in fail-safe mode if the plan's targets, constraints, estimate basis, or applicable contract cannot be determined.

## Runtime contract

Only when this skill is discovered, the self-contained guide below will be applied as a normative contract. This skill is the normative owner of the plan/runbook and does not load the old guide path.

## Guide

Strictly resolve the loaded Skill entrypoint through every symlink/junction to its existing final file; enumerate its real ancestors whose last two components are `link-targets/agents` and which contain both `AGENTS.md` and `guides/README.md`; require exactly one candidate, with the entrypoint and both sentinels still contained after real-path resolution, and use that candidate's grandparent as the instruction root. Stop on a missing, broken, escaping, malformed, or ambiguous location; never substitute CWD, the work root, `.git`, home defaults, or a machine-specific absolute path. Resolve requested logical paths against this fixed root and verify existence and real-path containment before reading. Fix the work root and Git target from the request and current Git state, independently of the instruction root.

The ability to execute the plan, approval status, external operations, and acceptance/rejection are left to each existing execution/authorization gate. This Skill does not replace them.

Stop in fail-safe mode if the plan's targets, constraints, estimate basis, or applicable contract cannot be determined.

Applies to creating, updating, and reviewing implementation plans and runbooks; read it before creating, updating, or reviewing an implementation plan or runbook. It includes the details of implementation-scale estimation and of runbook/plan history management.

### Plan file location

- Unless the user or the caller names another destination, create a new implementation plan or runbook as `<short slug expressing the contents>-plan.md` in the agent-artifact directory that the always-applied `.local/` rule defines (`.local/` directly under the work root, or the alternative directory a repository names), and keep its history file in the same directory. Do not ask the user to confirm this location.
- Create and check the directory as that rule orders before writing the plan; its `.local/.gitignore` contains only `*`.
- Updating an existing plan keeps its current path.

### Required plan contents

- State the completion state as a resolved premise decision and whether repository changes are needed. Do not assume a PR is the completion state; attribute user decisions or explicitly delegated recommendations.
- Include the goal, scope/exclusions, constraints, target checkout and branch (explicitly not applicable if there is no repository), acceptance conditions, steps, estimates, dependencies, and verification evidence needed to assess the result.
- Name the implementer (default proposal: Codex, overridable by the user) and the plan-review strength. Default to independent Advisor and Codex reviews; where the target repository has a verified plan/result selector, the plan seat may instead be filled by a qualified independent reviewer under `execution-lifecycle-gate`'s Review contract. A low-risk read-only plan may propose lighter review only with all mandatory triggers false and user approval. Mandatory-trigger plans cannot be lightened.
- Write the plan to a file before its initial review. A request to create a plan authorizes that review. Approval of the plan authorizes later flow-defined reviews, without granting external-operation authority except the plan carve-out in `external-operation-authorization` "Pull request creation and state". When plan approval is omitted under `execution-lifecycle-gate` "Approved scope and duplicate approval", the task delegation authorizes the later reviews.
- For Codex implementation, record the appointment inputs: repository/task/checkout, permitted external operations or none, whether worktree creation is permitted, and Worker/spot-reviewer model and effort selections (including unspecified fields). These are inputs to the current appointment contract, not an automatic expansion of its authority.
- Plan work in the existing checkout, switching branches as needed. Propose a worktree, with the reason, only when isolation is genuinely required and the existing checkout cannot serve; create it only with explicit approval, including approval of a plan specifying its creation. Edits to published instructions, including approval-relaxing ones, use the main checkout on a task branch with immediate visibility accepted.
- Give concise operational verification steps, preferring autonomous Claude operations within existing authority. Specify user actions only when needed, and project-required PR screenshots when applicable. Put user-action steps and their immediate stop points in the verification steps. List only the permissions those steps require, such as permission to run a test, in Approval Candidates. Keep readiness confirmation out of Approval Candidates. Plan approval does not establish readiness under the common kernel's "Interaction / Autonomy" rule.
- If a verification check is intentionally expected to fail until a later step, identify the check and that step in the plan. The implementer reports the expected intermediate failure separately from successes and unexpected failures.
- For repository changes, assign each operational verification case to stage 1 (normal path) or stage 2 (detailed cases). In stage 1, cover cases demonstrating the claimed effect and define the minimum controls where that effect must be absent. Costly controls may be assigned to stage 2 along with corner cases. When the candidate is expected to be non-operational under `execution-lifecycle-gate` "Stage-2 operational verification", assign the stage-2 cases as tabletop or fixture cases checked against the final text — or, when the plan defines zero stage-2 cases, record why no tabletop case is definable, as that section's stage-2 skip requires — and recheck the classification against the actual complete diff before stage 2.
- For repository changes that add or change runnable automated tests, list them as mutation-testing targets under `execution-lifecycle-gate`. Record when they target no changed code, and give the reason when omitting mutation testing. Tabletop fixtures that are not executed are not targets. Record when no runnable automated test is added or changed. Mutation testing is not a stage-1 or stage-2 operational-verification item; under `execution-lifecycle-gate` 2a, write the initial mutation-testing run in the plan's steps after the implementation and any spot corrections are committed and any selected spot review has converged, and before slice review, detailed review, and push.
- For repository changes, the plan may record implementation complete after stage 1 succeeds and detailed review converges, with selected user review resolved first for a non-PR completion state, and may record operational verification complete after stage 2. Apply `execution-lifecycle-gate` "User normal review" and "Stage-2 operational verification" for the applicable review and verification timing. These progress milestones are separate from the agreed completion state and its authorized operations, which follow step 13 and, for a PR completion state, "PR review order".
- For operational plans such as load tests, specify abort conditions, monitoring, and cleanup, as well as the target, scale, and time window.
- Plan approval can pre-approve only the expressly stated UI capabilities, purpose, target, and scope under the kernel's UI rules. Effects on shared environments or external systems require separate authorization under `link-targets/agents/skills/external-operation-authorization/SKILL.md`; listing them in a plan is not that authorization, except the plan carve-out in `external-operation-authorization` "Pull request creation and state".
- Record the planned result-review strength and completion evidence for work without repository changes; commit/slice/autosquash/commit-map steps do not apply.

### The boundary between planning review and post-implementation review

The plan review does not include an exhaustive detailed review of details that do not affect the decisions that should be made before implementation.

The plan review points out matters that, if not determined before implementation, will lead to violation of requirements, actual harm, serious rework, or inability to verify, as well as important omissions regarding scope of approval, acceptance conditions, safety, security, data integrity, compatibility, and irreversible operations. Implementation details and representational completeness that can be verified and adjusted at low cost and safely from implementation results and do not change these decisions should not be pointed out simply because they are missing.

The plan review also points out an unresolved premise decision (see "Premise decisions before drafting"), including one left in `承認候補` (Approval Candidates), an open-issues list, or an assumption without the attribution that section requires.

The plan review also points out the initial mutation-testing run scheduled as a stage-1 or stage-2 operational-verification item, or after slice review, detailed review, or push, instead of at the position `execution-lifecycle-gate` 2a defines. Reruns after corrections follow the Mutation testing contract's reruns rule.

The plan review also points out a missing `周辺影響チェック` section. In reviewing that section, identify affected areas left outside the plan and findings left without a disposition. Check nearby areas independently of the planner's recorded ranges. Use the same materiality criteria above for findings from that check, including whether deciding after implementation would risk a requirement violation, serious rework, or inability to verify.

In the post-implementation review, the requirements conformance, actual behavior, regression, danger, and verification results of the fixed implementation target are determined, not the density of descriptions in the plan. The existence of a post-implementation review should not be used as a reason to postpone necessary judgments or significant uncertainties before implementation.

### Premise decisions before drafting

A premise decision is a user judgment that shapes the plan itself and can be answered from information available during planning. It meets all of the following: its answer materially changes the plan's steps, scope, target (such as the checkout, branch, or pull request), verification approach, or handling of existing data; a wrong guess would cause a requirement violation, serious rework, data loss, or an outcome the user would not accept; and it cannot be determined uniquely from explicit instructions or available local material. Choices that the planner can make and adjust safely at low cost are ordinary plan content, not premise decisions. A judgment that can only be made from state known at runtime remains a conditional approval candidate.

Premise decisions are clarification questions, not approval items. An answer fixes the plan's shape only; it is not runtime approval or authorization, and operations in the resulting plan that foreseeably need permission are still recorded in `承認候補` (Approval Candidates). Rules that keep approval items from being collected in advance do not defer premise decisions.

- Ask a premise decision as soon as it is identified and its options can be presented, and at the latest before writing the parts of the plan that depend on it. Ask the open premise decisions together in one round, with the relevant findings, the options, and a recommendation for each. If the planner cannot ask the user directly, return them to the caller as questions instead.
- Do not defer a premise decision by writing it into `承認候補` (Approval Candidates), an open-issues list, or an assumption.
- Record each answer in the plan body where it applies, as a current premise with a short attribution such as `ユーザー判断` (user decision) or `委任` (delegated to the agent). It needs no dedicated section or identifier. When the user explicitly leaves the choice to the agent, record the recommendation as delegated; it counts as resolved. When the user is also unsure, follow the always-applied clarification rules instead of recording a recommendation.
- An explicit one-shot instruction such as `そのまま実行して` ("just run it") delegates premise choices within its stated bounds; record recommendations as delegated rather than inventing user approval. It does not authorize worktrees, UI, environment operations, or unnamed external operations, and does not permit lighter reviews.
- While a premise decision is unresolved, the plan is not complete: do not present it as complete or submit it to plan review.
- When updating a plan, apply the same rules to premise decisions that the update raises or that arise because an agreed premise no longer holds, before revising the affected parts. A premise decision that surfaces during execution is handled by the existing execution gates.

### 周辺影響チェック

Check slightly beyond the explicit requirements for surrounding impacts and missing requirements while gathering planning evidence. Finish the check before completing the plan. Choose the read scope for each plan based on what the proposed change touches. Record why that scope was sufficient. The following bullets are examples of what to consider.

- Consider direct users, callers, and dependencies of the change.
- Consider other places that describe the same rule, behavior, or value, including documentation, configuration, Skills, and tests.
- Consider implicit requirements such as failure behavior, compatibility, existing data, environment differences, and tests or documentation that need to change alongside the implementation.

Stay within existing read authority. Bound the target, scope, budget, and stop conditions under the common research rules, in proportion to the plan's scale and risk. Stop when further reading is unlikely to reveal an impact or omission.

Include findings necessary to achieve the goal in scope. Handle requirement or scope changes that need the user's judgment as premise decisions. Record operations that need permission in `承認候補`. Record other findings as exclusions or out-of-scope items without automatically expanding the plan.

Every plan has a `周辺影響チェック` section recording:

- The scope checked and why it was sufficient.
- The findings and their dispositions. Use `なし` if there are no findings, and still record the scope checked. `なし` attests only to the check performed.
- Unconfirmed peripheral ranges and their reasons.

Preserve this section when the Issue or PR body serves as an implementation plan or runbook under `review-consolidation`. Keep the existing format for maintenance limited to summarizing review findings. On plan updates, repeat the check for the affected portions.

### `承認候補` (Approval Candidates)

All plans have a dedicated `承認候補` (Approval Candidates) section, regardless of type or size. Approval needs that can be reasonably foreseen from information available during planning are candidates; do not include mere speculation. Record candidates discovered naturally during creation or updates, then check the completed plan once for approval candidates. No additional deep investigation is required solely to find candidates. Do not list an item whose only approval need is design approval that the approved scope covers under `execution-lifecycle-gate` "Approved scope and duplicate approval". Keep operations that need permission unless an existing operation authorization covers them.

Even if there are no candidates, do not omit the section; write `なし` (none). This only indicates that the plan was checked and no candidates were found; it does not guarantee that approval needs will not arise at runtime.

For each candidate, write at least **target/operation/cause**. Conditional candidates do not require the exact trigger to be determined, but instead explain what is likely to cause the approval need. Conditions, timing, reasons, etc. may be supplemented only when they are useful for understanding, identification, and re-evaluation at runtime, and if details are provided elsewhere in the plan, they may be referred to. Presentation formats such as bullet and table are not fixed.

#### Identifier

- Add plan-local identifiers `?1`, `?2`, ... to all active candidates, and make the active ID assigned to candidates unique within the current plan.
- The identifier namespace is for each plan artifact. The namespace is maintained for revisions of the same artifact, and is not reset for simple major revisions. You can start from `?1` only when creating a new plan as a separate artifact.
- The ID will be maintained after the revision as long as it can be reasonably determined that the same future approval need is required, and a new ID will be issued if it is unknown. Do not renumber by sorting.
- Do not reuse retired IDs, but keep them as retired ID reservations within the same plan artifact. This shall not hold candidate lineage / history / approval state, but only a set of IDs necessary to prevent reuse. The new ID must be unused for both active and retired, and must not overlap active and retired. The presentation format of reservation is not fixed.
- If 1:1 semantic identity is lost due to split/merge, retire the old ID and issue a new ID to the resulting candidate. Candidate-specific lineage is not recorded.
- Plan candidate ID and runtime approval item ID are different concepts and do not require matching or inheritance.

#### Maintenance

- When updating plan, candidates are updated if there is a reasonable suspicion that the changes will affect the candidates. Don't mechanically rescan the entire plan for every minor edit. When a significantly revised plan is completed, the entire plan is checked as a normal completion check.
- Candidates that no longer require approval are deleted from the `承認候補` (Approval Candidates) section and their IDs are retired. Leave important change history to the existing plan history rules and do not create a candidate-specific state/history store.
- When retiring an ID by deleting, splitting, or merging, the entire current-state content of the current plan is searched for its literal token (e.g. `?3`). Check that no dangling references remain except for retired ID reservations and explicit past history, and if they remain, fix or delete them in the same update. Do not rewrite past history.
- When updating the `承認候補` (Approval Candidates) section and completing the plan, confirm that active candidate ID assignments are unique and that active and retired IDs are not duplicated.
- Obtaining the corresponding approval at runtime does not delete the candidate or change its status to `承認済み` (approved). A candidate is not a runtime approval state, execution permission, or authorization state, and does not create, extend, or revive them. At runtime, evaluate the approval need and existing authorization contract from the current state.

### Why write estimated code amount?

"Simple implementation" is an unverifiable instruction, and it is impossible to determine whether you are violating it during implementation. The estimated number of rows becomes a proxy measure that can be self-checked during generation. The goal is not to reduce the number of lines, but to be able to detect when something deviates from the plan.

### Estimation unit

- Label each step in the implementation procedure with an estimated number of lines. Make it step-by-step instead of file-by-file (if one step spans multiple files, you can add them together).
- Exact accuracy is not required. It is enough to estimate the right order of magnitude. The distinction between 20 lines and 30 lines is meaningless, but the distinction between 30 lines and 300 lines is.
- You can write it with some width (for example, 45 to 65 lines). In that case, excess determination is based on the upper limit of the range.

### Counted and excluded

- Exclude: test code, automatic artifacts, migration generation, configuration files, comments, and empty lines.
- Estimate test code separately from implementation code. Including test code in the implementation estimate can create pressure to remove tests merely to meet the line-count target.
- Deleted lines of existing code are not counted.

### If the estimate is exceeded

1. Let E be the step's estimated counted lines, using the upper bound for a range, and A the actual counted lines. Stop implementing the step when both `A > 1.5 × E` and `A > E + 30`. At `A = E + 30`, the second condition is not met.
2. Categorize and report the reason for the excess. (a) The estimate was lax (b) The requirements were more complex than planned (c) Elements not included in the plan were added.
3. Show countermeasures. In case (c), explicitly check whether the element is really within the scope of the request.
4. Get approval before proceeding.

During explicit one-shot delegation, excess for reason (a) or (b) may proceed within the fixed scope and must be reported. Reason (c), scope expansion, a newly arising mandatory-trigger decision, risk acceptance, or missing evidence still stops the affected work at that decision; complete only independent authorized work. This exception does not supply permissions or override Advisor `REQUIRES_USER_DECISION`.

The lower limit of the absolute value (+30 lines) is included in the threshold because if you stop frequently at small steps, there will be a lot of rework and the entire rule will be ignored.

### When implementation is below the estimate

Also report on the downside. Check for any missed requirements, unimplemented branches, or sections left as stubs. Over-implementation is visible in reviews, but under-implementation is invisible.

### What not to do to fit within the number of lines

The number of lines is only a soft goal, and it is prohibited to achieve it by sacrificing the following. If it does not fit, please report as above.

- Drop part of the requirements/specifications and use TODO or stubs
- Eliminate error handling, guard clauses, and input validation
- Packing into one line (nested ternary operators, multi-level method chains)
- Eliminate intermediate variables, shorten naming (contrary to "Do not use short names" of `AGENTS.md`)
- Omitting type annotations and comments

### Indicators to be written in addition to the number of rows

Constraining only the number of lines rewards over-abstraction with fewer lines. “One generic function” has fewer lines than “3 explicit functions,” but it has a higher cognitive complexity. Therefore, be sure to specify the following in your plan. Don't just write the number of lines. Write a number for each step and also write the total at the end of the plan.

- Number of new files to create
- Number of new abstractions to be introduced (classes, interfaces, generics, abstract bases)
- Newly added dependent packages and setting items

Since these cannot be disguised by compression, they may be better suited for detecting excessive implementation than the number of lines.

### Differences in the meaning of the number of rows depending on the layer

The meaning of line counts differs by orders of magnitude across layers. Do not compare them on the same basis.

- DI registration, configuration binding, DTO/type definitions: More lines, but less complexity. Even if it exceeds it, it is almost not a problem.
- Domain logic, state transitions, and conditional branching: Line count excess directly indicates increased complexity. We look at the excess here seriously.
- UI/Template: Markup is large, so estimate only the logic part.

### Runbook/plan history management

- Unless there are more specific instructions, this section applies only to the creation or updating of runbooks and implementation plans that describe operational procedures, and does not apply to regular plans or task memos. In the following, both will be collectively referred to as the "main body".
- The body of the document describes the currently valid procedures and the current assumptions and decisions necessary for their implementation and judgment. The main body is treated as the source of the current content, and the history file is treated as supplementary material.
- Do not create a history file just because it is the first creation or because of minor changes.
- Create `<stem>.history.md` in the same directory as the main body only when the reason becomes worth referencing independently in the future, such as substantial withdrawal or conversion of procedures/policies, handover with decision history, audit/incident tracking, repeated review of the same decision, etc.
- If you are unsure whether the change is minor or meets the conditions for creating a history, do not create a history, but create one when a substantial opportunity arises.
- The history records the date of the decision or change, a summary of the change, the reasons for it, and, if applicable, the alternatives and impacts considered. Do not copy the text of the main text, and do not record corrections only to the expression. There is no need to go back and restore minor changes made before the creation of the history file.
- If the main body is under git management, the commit SHA of the repository HEAD at the time of modification can be added as an optional item, so that history and code state can be matched in chronological order.
- Create a relative link from the main body only if the history file exists. Do not create empty history files or links to non-existent history.
- Deleting and organizing existing entries is done only when there is an explicit instruction from the user. Leave entries that explain current behavior and future investigations, and leave them if you are unsure. Deleting history is irreversible, so don't go for it.
- Even when cleaning, do not remove entries silently. Leave a one-line marker at the beginning of the history file saying “Organize entries before YYYY-MM-DD on YYYY-MM-DD (reason: ...)” so the interruption in the history can be identified later. Do not create silent gaps.
