---
name: external-operation-authorization
description: Handles semantic authorization boundaries for operations with external effects, matching just before execution, consumption, retry, read-back, and operation records.
---

# External operation authorization

## Discovery contract

- Host fallback: required

- Positive trigger: Determine the authorization or execution lifecycle of logical operations with external effects such as push, external service/API write, post, publish, deploy, etc.; or author or maintain the placement of these authorization rules in the instruction layout.
- Negative trigger: Only unrelated local work/verification is performed, with no external operation and no authoring or maintenance of this authorization instruction layout.
- Conditional dependency: The GitHub service, approval discovery, external posting, and review evidence Skills are each applied only when their own responsibilities arise, and the authorization boundary is not defined redundantly.
- Failure mode: If the target/operation/approval/boundary or execution result cannot be confirmed, stop in fail-safe mode and do not perform any external operations.

## Runtime contract

Only when this skill is discovered, the self-contained guide below will be applied as a normative contract for external-effect authorization. Discovery of approval requests, creation of post content, GitHub-specific API, and review evidence will be entrusted to different owners.

## Guide

Applies to logical operations within a delegated task. Use the boundary and lifecycle below for operations with external effects.

### Authorization layers

Keep four independent conditions. No layer supplies another layer's authorization.

1. Semantic operation authorization comes from explicit user instructions and applicable policy, including "Standing task authorization" and more specific rules.
2. Publication content authorization is governed by the `external-posting` Skill.
3. Runtime tool permission (allow, deny, ask, approval policy, and sandbox) determines technical execution. Honor those controls even when the operation is semantically authorized.
4. Account and API permissions establish technical access only. Do not bypass missing permissions.

Approval of local file changes does not serve as approval of external operations.
- The target of external operation, logical operation, semantic content range, reflection destination, disclosure range, execution entity, and authority are fixed before execution. Do not interpret mere consent to operating procedures as approval for publication.
- Before the authority boundaries for external operations are determined, only ordinary local work as described under "Policy provenance" can be performed. Commit reversibility is not a substitute for external approval.

Approval of external operations is tied to the semantic range of operations permitted by the user or by applicable policy, rather than to the completed command or transmission body itself. This range is called the **authorization boundary**. Boundary is not a mechanism to automatically fix concrete values or hand over approval to subsequent work indefinitely.

Immediately before each trial, the execution entity checks the current target and operation against the boundary, and records the matching results in the operation record.

### Standing task authorization

Confirm the user's task delegation in the current session (request, appointment, or explicit one-shot instruction), a legitimate access route, and the task scope. Ownership or access alone does not grant authority. Within scope, independently perform reversible operations with limited impact. Judge the actual effect, recoverability, impact on others, and publication or notification side effects. Ordinary foreseeable minor side effects are acceptable. Apply boundary recording, verification just before execution, and applicable read-back to each operation. No per-operation approval, fixed task-wide success count, or kickoff enumeration is required by this rule.

Examples include task-branch pushes, updates to the task's own Draft PR, PR body updates, comments on the task Issue or PR, Draft and ready transitions subject to their gates, and creation or updates of task-related Issues. For PR creation, see "Pull request creation and state". Outside GitHub, examples include local file operations under the kernel's scope checks, changes to settings files tracked in the task repository that neither expand permissions nor relax safeguards, and creating or updating external-service artifacts for the task.

**Exceptions.** Require explicit user instructions or an applicable specific grant. Explicit prohibitions, missing permissions, and mandatory stops still block execution.

- Merge, auto-merge, and Issue close. The user or an independent AI merge executor under "Merge execution role separation" owns merge and auto-merge, subject to explicit or conditional authorization. Standalone Issue close remains with the user or Orchestrator under its existing authorization. Authorization to merge or set auto-merge also covers the automatic closing of reviewed Issues under "Closing references" in the `github` Skill. Any other Issue close needs its own authorization.
- Direct push to the default branch.
- History changes or record overwrites that "Published artifact modification (provisional)" reserves for explicit instructions.
- Deletion of remote refs, comments, or external data.
- Permission changes, effective privilege expansion, or relaxation of safety restrictions.
- Changes to hosted repository or service settings, including merge options and branch rules.
- Disclosure of secrets or private information.
- Destinations outside legitimate delegated authority and task scope, such as an unrelated upstream PR or out-of-scope repository. A delegated task destination in an organization's repository can qualify. An upstream repository where the user has no existing participation can qualify if the delegation explicitly names it and the disclosure and human-action rules are met.
- Operations beyond the disclosure baseline, including changing visibility, forking, or republishing to another destination.
- Operations asking a human other than the user to take new action.
- Production adoption, deployment, and `chezmoi apply`, subject to the Production adoption rules.
- Irreversible operations or those with substantial impact on third parties.
- Explicitly prohibited operations, insufficient permissions, and mandatory stops.

**Disclosure baseline.** Check the task destination's current visibility and audience immediately before the operation, independently of destination authorization. First publication within that baseline can qualify, including the first push to a delegated organization repository or first comment on an existing Issue.

**Human notifications.** Ordinary notifications to participants of an existing task thread can qualify. New requests for action include review requests, assignments, mentions, ready transitions and non-Draft PRs in repositories shared with other people, and PR creation that automatically requests human review. A Draft PR that asks nobody to act can qualify even in a shared repository. Only a user instruction or the target repository's agent instruction file explicitly naming the operation can grant this exception. CODEOWNERS and automatic reviewer assignment are effects to check, not grants. The exception does not arise in a repository where only the user participates.

**Decision and continuity.** Proceed autonomously when the standing rule clearly applies. If unclear, consult an available local Coordinator or Advisor for advice, or assess it directly if none is available. Escalate unresolved material risk or authority uncertainty to the user. The standing policy lasts until changed or revoked. In a new session rediscover its source, confirm current task delegation, and determine scope again. Apply "Suspension/resume and non-inheritance of approval"; an Issue does not substitute for delegation.

**Policy provenance.** Any provision in the governing instruction set that grants or widens authority in any layer is valid only in its default-branch version. This includes standing task authorization, "Posting content (provisional)" in `external-posting`, the kernel's "Task-commit rewrite exception", "Push special rule" including its force-push conditions, "Approved scope and duplicate approval" in `execution-lifecycle-gate`, PR-creation and initial-state grants and cross-model ready route declarations in the target repository's agent instruction file (checked against that repository's remote default branch), one-shot and appointment scope in `execution-lifecycle-gate` and `codex-orchestration`, guides, and the ChatGPT custom instructions and Orchestrator guide.

A differing working-tree, index, or unmerged version grants no authority to any task, including the task that created or changed it.

Ordinary local work, such as edits under the kernel's scope checks, builds, tests, branch creation and switching, local commits, logs, and `.local/` artifacts, needs none of the remote evidence or routine checks below and does not stop when they are unavailable. A differing version still never widens the authority of that work. No routine comparison is required. When a provision is known to differ, for example because the task or branch changes it, apply the default-branch version, identified from the local remote-tracking ref of the default branch, such as `origin/<default>`. A local branch may hold unpublished commits and cannot serve as this source. If the remote-tracking ref does not exist, do not rely on the differing provision. Apply the narrower reading.

Run the following checks immediately before any external operation and before a local operation that relies on an exception otherwise requiring explicit instructions, such as the kernel's "Task-commit rewrite exception":

- Establish each governing repository's current remote default-branch SHA with current evidence, for example a read-only `git ls-remote <remote> refs/heads/<default>`. If current remote evidence cannot be obtained, mark provenance `INDETERMINATE`. If that SHA differs from the local remote-tracking ref, fetch to update only the local remote-tracking refs, or mark provenance `INDETERMINATE`. Confirm the local ref matches the observed SHA before comparing contents.
- Check every governing file the decision relies on. Verify each policy path is clean using status and compare its loaded content against the verified default-branch revision. If a loaded version cannot be verified, use the verified default-branch version. If it cannot be consulted, mark provenance `INDETERMINATE`.

An `INDETERMINATE` provenance result stops only the operations that rely on the provision.

In another repository, resolve the `~/.agents` links to their actual policy repository. The user verifies ChatGPT custom instructions at deployment. The custom instructions reference the governing Skill and grant no additional authority. ChatGPT relies on the Skills it retrieves from the current `master` for authority, and that retrieval satisfies provenance for those Skills. Apply user narrowing or revocation immediately regardless of fetch state.

**Delegation and precedence.** Subagents and child CLIs, including Advisors, evidence children, and Workers, have no independent standing authorization. They operate only within the scope explicitly passed by their parent. Specific Skills, repository instructions, and role restrictions take precedence. State the content, reason, and scope of additional restrictions. Revisit them when the applicable policy changes or causes operational friction. A fixed expiry or periodic audit is unnecessary. Obtain user approval before expanding privileges or relaxing safeguards. An approved scope under `execution-lifecycle-gate` "Approved scope and duplicate approval" supplies that approval for the content of a rule change. Actually changing permissions or settings remains an operation that needs authorization.

### Merge execution role separation

The submitting side includes all PR creation, submission, implementation, and coordinating actors, including their delegates and proxies acting on their behalf. The submitting side must not merge, enable auto-merge, or enqueue or schedule a merge for that PR by default. Do not circumvent this restriction by changing sessions or proxies or by directly updating the default branch.

The user may merge directly. An AI merge executor must hold its own current user delegation and explicit or conditional authorization covering the specific PR and operation. Independently verify and record in the operation record its role, implementation nonparticipation, fresh independent context, and a model family different from every AI on the submitting side, using actual runtime or service evidence. Self-report, a different version or tier of the same family, a new thread, service or account name alone, or acting as a submitting-side proxy is insufficient. A verified different family in the same service can qualify. Handoff and reviewer status do not grant authorization. If independence, identity, authorization, target, or legitimate access cannot be verified, hold. The executor rechecks the current head, applicable final gate and acceptance, findings, CI, checks and protections, stop notices, authorization conditions, and reviewed closing references before the operation.

**Verified submitting side for agent-App submissions.** For a pull request created by the bot account of an agent-dedicated GitHub App, treat the submitting side as verified for the family comparison above when all of the following hold: (a) the platform record shows that the pull request was created by that bot account, not by a user-named account; (b) the pull request body carries a declaration of every AI that participated, including delegates, and no declared AI is of the same model family as the merge executor; and (c) the declaration is consistent with the other available evidence, such as commit records and conversation records. The same treatment applies to an Issue created by that bot account carrying the same declaration, which is likewise mandatory for Issue creation through that route. The agent-dedicated Apps covered by this route are `the9ball-muse-agent` and `the9ball-dot-agent`, whose bot accounts are `the9ball-muse-agent[bot]` and `the9ball-dot-agent[bot]`; Apps shared across products, including official integration Apps, do not qualify. For this route, the platform creation record is the service evidence for the submitting side's composition, read together with the declaration and the consistency check; a declaration without the App creation record remains a self-report and is insufficient. When any condition is unmet, this treatment does not apply: verify the submitting side under the ordinary rule above, or hold and ask the user. This treatment is not an exemption from role separation; it settles only which AIs are on the submitting side. Bot authorship is a record of the creation route: it is not evidence of which AI wrote the content, and it does not prove family independence. A false declaration that no other evidence contradicts is not detected by this treatment; it guards against mix-ups in merge execution, not against malicious forgery. The executor's own delegation, authorization, independence, and rechecks, and every applicable gate, still apply.

Only a direct explicit user instruction naming the specific PR, operation, and submitting-side executor may exempt that executor from role separation for that operation. Ordinary implementation, Ready, conditional merge authorization, one-shot completion labels, reviews, or recorded acceptance do not imply this exception. The exception removes no other authorization, verification or gate requirement. Authorized cancellation of unsafe or pending auto-merge remains available. No new technical permissions are granted; existing non-AI automation is unchanged.

### Push special rule

Use "Standing task authorization" for a push that satisfies all conditions below. Honor any repository instruction or setting that requires a prompt or forbids the push.

- Working repository: The destination repository is the task's working repository. An explicit push to another repository must name it and covers one push unless the user specifies a longer duration.
- Remote: The push goes to the push remote of the current branch as Git resolves it (`branch.<name>.pushRemote`, then `remote.pushDefault`, then `branch.<name>.remote`), or to `origin` when none is set. Do not add a remote or change a remote URL to come within this approval.
- Destination ref: The push creates or updates exactly one branch under `refs/heads/` that is not the remote's default branch. Determine the default branch from current remote evidence such as `git ls-remote --symref <remote> HEAD`, and the ref to be updated from an explicit `<src>:refs/heads/<dst>` refspec or from `git push --dry-run --porcelain` output for the same command. If either cannot be determined, treat it as `INDETERMINATE`. Tags, `--tags`, `--follow-tags`, `--all`, `--mirror`, `--push-option`, and pushes that update more than one ref are outside this approval.
- Push mode: Deleting remote refs is outside standing authorization. Force push qualifies only under the conditions below.
- Sending range: The commits sent, `<remote>/<dst>..<src>` (or the commits after the merge base with the default branch for a new branch), are those created in the current task, those already on the remote default branch, or those the user asked to include. If the range contains commits whose origin cannot be explained, stop.

Immediately before any push, confirm the unique repository, remote, sending ref, execution conditions, actual range, command, and disclosure baseline against its authorization. Stop if any commit is outside the authorized range. Record and revalidate each additional push as a new logical operation. An explicit instruction must cover additional pushes or changed targets outside its recorded scope.

For a standing force push, verify all of the following:

- The destination is this task's own working branch and qualifies under "Published artifact modification (provisional)".
- Every remote destination commit after the task-start fixed merge base with the default branch is recorded as created by this task. Shared history at or before that base is excluded from the ownership check.
- Immediately before force push, recheck with current evidence that no human review is recorded. A check at local rewrite time is insufficient.
- Verify reachability using the required ref set in "Published artifact modification (provisional)".
- Use `--force-with-lease=refs/heads/<dst>:<sha>` with the destination SHA observed in the current task.

Any other force push requires explicit user instructions naming the force option and target ref.

### Pull request creation and state

Working-branch push follows "Push special rule". PR creation and updates to the task's own Draft PR follow this subsection. For changes subject to `execution-lifecycle-gate`, follow its "PR review order" for marking ready or creating a PR ready and for the final gate. For such lifecycle-governed changes, that section, including its "Cross-model ready route" under a `cross_model_ready_route: enabled` declaration verified on the remote default branch under "Policy provenance", is the sole definition of the ready conditions; explanatory-documentation-only changes exempt from `execution-lifecycle-gate` instead follow the ready conditions in the next paragraph. This subsection governs only the authorization for the PR operations themselves, and neither the declaration nor the route grants that authorization. The designation of a designated Ready-transition actor follows "PR review order" in `execution-lifecycle-gate`. That designation grants no authorization for the Ready transition; the transition requires the designated actor's own applicable authorization under this subsection, including the "Human notifications" grant in a shared repository.

For explanatory-documentation-only changes exempt from `execution-lifecycle-gate`, the submitter may mark the PR ready or create it ready after recording all of the following in the PR body:

- The basis for determining that the change is exempt.
- The full SHA of the actual PR head.
- The results of required repository-specific checks.
- The self-check results and outstanding items.

When a `draft_review_flow` declaration verified under "Policy provenance" applies to the PR, these conditions alone do not permit Ready. Create the PR as Draft, complete step 2 of "Draft review flow" in `execution-lifecycle-gate` with an approval-equivalent autonomous-agent review of the current head and no unresolved gate-blocking finding before marking it ready, and obtain an approval-equivalent local-agent review of the current Ready head under step 4 before the merge.

Do not record a lifecycle gate PASS for exempt changes. If the exemption cannot be determined, ask the user. Apply the same "Human notifications", merge and auto-merge authorization, and protection requirements. Merge and auto-merge require separate authorization.

PR creation requires one of the following grants:

- An explicit user instruction authorizing the PR creation, including a one-shot instruction that names it, such as `PR作成まで進めて`.
- A plan the user actually approved in the current session that expressly names PR creation in the task repository as its completion state or an operation. A plan with omitted approval does not qualify. This grant covers only that PR creation and no other operation.
- A standing grant in the target repository's agent instruction file, verified against its remote default branch under "Policy provenance".

"Standing task authorization" alone does not authorize creating a PR. Apply user narrowing or revocation immediately.

When authorized, create the PR and update the task's own Draft PR autonomously, including before stage 2 or the final gate, unless a mandatory stop or specific restriction applies. Early creation is optional; the executor, such as the Coordinator, decides when to create it. Do not request approval again when existing authorization covers the operation.

Create PRs as Draft by default. The target repository's agent instruction file may set another default under "Policy provenance". Create a PR ready only if its head meets the applicable ready conditions and record the ready result with the full head SHA, as for marking ready. Otherwise create it as Draft. Also create it as Draft when a non-Draft PR would need a missing "Human notifications" grant.

The autonomous agent (thread or session) that creates a PR arranges to detect activity on that PR itself: review comments, review results, CI results, and state changes such as ready transitions, merge, and closure. Confirming the GitHub subscription state alone does not satisfy this; the agent sets up a route that actually reaches it and that it can react through, such as monitoring, periodic checks, or received notifications, as the environment allows, and verifies the subscription state as a supporting step. On detection, the agent acknowledges, acts, or reports under the applicable rules, including the notification rules in `external-posting`, and hands over anything beyond its scope to the user or the responsible party. Monitoring continues until the PR is merged or closed or the responsibility is explicitly handed over; if the session ends or monitoring otherwise cannot continue, the agent records and reports the handover destination or the risk of undetected activity instead of stopping silently. This applies only to the creating autonomous agent; it imposes no duty on humans or other participants and changes no review, merge, or other authority or duty.

Apply "Disclosure baseline", "Human notifications", third-party impact limits, and "Published artifact modification (provisional)". A non-Draft PR or ready transition in a shared repository is a new request for human action and requires the grant specified under "Human notifications".

**Reviewer safety Draft transition.** Under "Standing task authorization" and verified default-branch "Policy provenance", the same accountable reviewer that issued an unresolved `HOLD` with an established gate-blocking finding in the applicable review (not optional findings alone or provisional screening) may return that PR from Ready to Draft. This grant applies only within the reviewer's current delegated task scope and role restrictions, including parent authorization where required; it supplies no write authority to a read-only reviewer or evidence child. Verify that only the user participates as a human in the repository and PR, using current evidence such as commit authorship, reviewers and comments; public visibility or personal ownership alone is insufficient. There must be no material third-party effect. Apply the disclosure, human-notification, third-party impact, publication, runtime and account authorization checks, including authority to record the action in a comment on that PR.

Immediately before the transition, verify the identified PR is open and Ready and its full current head SHA equals the reviewed head SHA. If the head changed, the PR is already Draft or not open, any condition or authority is uncertain, or the user has instructed that it stay Ready, do not change it; report the HOLD and the actual state or uncertainty. Use the authorized operation (for example, `gh pr ready --undo` or an authorized equivalent), read back the actual PR state and head, and record the result, reason and reviewed full head SHA in the operation record and an authorized comment on that PR. If the result is ambiguous, inspect and report without claiming success or blindly retrying. This grant covers only returning the PR to Draft; it grants no Ready restoration, branch or PR body edit, merge, auto-merge, close or other operation. The transition neither resolves the HOLD nor withdraws other reviews. Only the submitter may restore Ready under the applicable authorization after all required review evidence is CLEAR for the current head and the ordinary Ready conditions hold. Where a designated Ready-transition actor is designated under "PR review order" in `execution-lifecycle-gate`, that actor performs the restoration instead of the submitter; this grant never authorizes the reviewer to restore Ready. An instruction to keep Ready does not clear the HOLD or authorize merge.

### Published artifact modification (provisional)

- Before human review is recorded, the task may edit its own posts and locally rewrite its published task commits. Any force push must also satisfy "Push special rule".
- For the local rewrite, prove task ownership from the ledger and limit the rewrite to task commits after the fixed base. Require a clean working tree and index, no untracked files, and a recorded recovery procedure. In a link-published checkout, use only a worktree-free rewrite with an identical tree under the kernel's "Task-commit rewrite exception".
- Verify the rewrite range is unreachable from all other refs, including the default branch, other branches, tags, and different PRs' service-managed head refs. Use the following required ref set and evidence for both local rewrite and force push.
  - Local evidence includes every local ref, including local branches, local tags, and remote-tracking refs of all remotes.
  - Use a read-only `git ls-remote` of the destination remote to list all `refs/heads/*`, `refs/tags/*`, and `refs/pull/*/head`, including refs absent from the local fetch configuration. Obtain this listing before deciding on a local rewrite and immediately before any push under this exception.
  - Exclude only refs representing this task's own branch: its local branch, its remote-tracking refs, the destination's `refs/heads/<task branch>`, and its own PR head.
  - A missing object may be retrieved through a read-only fetch by SHA that leaves branches and tags untouched, or into a temporary non-branch namespace such as `refs/tmp/...`. Delete any temporary evidence refs before judging reachability from the required ref set. If the required ref set cannot be established or a required object still cannot be obtained, stop as `INDETERMINATE`.
  - Forks with no linked PR cannot be enumerated. This is an accepted residual risk.
- After a human review, add record corrections by appending or creating follow-up commits. Rewriting reviewed commits, force-pushing such a rewrite, or overwriting or deleting reviewed records requires explicit instructions. This includes editing a comment a human reviewed or replied to. The following open PR body rule permits replacing its presentation, not erasing the underlying evidence or modifying reviewed acceptance conditions without authority.
- In an authorized open PR body update, replace the current-state presentation rather than appending history. Limit it to:
  - Purpose and scope, current comparison identities and diff summary, current exact-head review, verification, CI and ready-check result summaries (explicitly pending, not established or unconfirmed when applicable), unresolved items and necessary evidence references.
  - Gates before merge or Apply: required states, evidence, decision owners and outstanding authorization. Retain safety-critical dependency states, not detailed operating procedures.
  - Minimal handoff boundary: only submitter and designated Ready actor identities and roles, ordering party's delegated scope, recipient's authorization ceiling and references to outstanding decisions.
  - Current acceptance conditions, closing references, templates, mandatory plan/runbook sections, and items another applicable contract requires in the body; this presentation rule does not remove them.
- Keep execution logs, command lists, individual execution progress, detailed operating steps and their sequence, detailed handoffs and FIX history outside the body even for the current head. Use authorized PR comments, Issue comments when needed, the existing ledger or canonical procedure documents; keep result summaries and necessary references in the body.
- Preserve prior-head reviews, verification, CI, ready checks and FIX history in commits, PR/review comments, timeline and existing ledger, not by reproducing them in the body. Refresh same-head results in place. Never use old PASS, acceptance or review_gate as current evidence. Restate still-open issues and keep necessary evidence references, including current composite evidence under Post-Ready limited rereview.
- Before replacement, confirm that important evidence or reviewed judgments recorded only in the body remain retrievable from enduring records; if missing, preserve the necessary evidence in an authorized record and read it back. HOLD when preservation is impossible or uncertain. Do not expose private ledger details or alter existing reviewed comments, commits, or adoption records.
- Preserve an Agent App's creation-time AI declaration footer byte-for-byte; supplement it with a separate current declaration of later submitting-side participants, including delegates, without contradiction. A creation-time declaration alone does not establish complete participation. If the full submitting side cannot be established, use ordinary evidence or HOLD. This does not change the Verified submitting side conditions or prove model execution or independence.
- Apply this presentation rule to new PR creation and the next authorized update of an existing open PR once the rule takes effect on the default branch. No retroactive bulk rewrite or new authority; closed PRs retain their existing record protections. Follow the github Skill's Body text transport checks.
- Reviews, comments, approvals, and replies from service-typed accounts (GitHub `Bot` type, `[bot]` accounts, or GitHub Apps) or accounts the user has designated as agents are agent reviews and do not trigger this boundary. For every other account, including the user's, count a post as recorded human review unless the task ledger records its comment or review ID as posted by an agent. The execution lifecycle independently determines review-evidence validity. Explicit prohibitions retain precedence.
- After formal adoption or release, such as a merge into the default branch, a release or tag, or a deployment, modifying the adopted or released artifacts, including rewriting or force-pushing their history and overwriting or deleting their records, requires explicit instructions even when no human review is recorded. Make later corrections through new commits or PRs under the normal rules. Updating the labeled current-status portion of a PR body, such as a final status note after merge, remains allowed.

### Boundary record

When approval is obtained or standing authorization is applied, record at least the following items in one boundary record.

* `authorization_id`
* Basis of user instructions and time of acquisition, plan approval (plan identity and section) for PR creation under "Pull request creation and state", or for standing authorization, policy default-branch SHA and section plus current task delegation
* For an operation covered by a valid conditional pre-approval under `execution-lifecycle-gate`, the direct user instruction and evidence that its conditions hold. Apply "Separation from review evidence".
* the purpose
* target or safe target selector
* Allowed logical operations and upper limit of target set; record the explicitly instructed count and scope, or one success per logical operation under standing authorization
* semantic content range
* Reflection target and disclosure range
* User entity, account, permission route, authority limit
* Preconditions and explicit exclusions
* Completion, cancellation, revocation, and revalidation conditions
* Any explicit retry limits, plus the failure cause and evidence of improvement for each proposed retry

### Suspension/resume and non-inheritance of approval

Plans, issue texts, REVIEW-SUMMARY, HANDOFF, and task-continuity memos are not substitutes for boundary records. For the limited PR-creation grant from current-session plan approval, see "Pull request creation and state". Merely rereading those documents will not generate, extend, or reinstate the authorization.

After suspending, resuming, or moving the environment, ensure that the original user instructions and unconsumed operational state can be reapplied to the current target.

### Verification just before execution

Even if the specific values differ from those at the time of approval, the method of comparing values is selected depending on the nature of the item.

- The items to be compared for identity are the specified target or selector, actor, account, path, reflection destination, public scope, and upper limit of authority.
- Each target expanded from a selector is compared for membership in the set allowed by the selector. Membership determination of a selector is limited to enumerable physical identity evidence, and semantic inclusion is not the basis for granting membership.
- Items to be compared for semantic inclusion are purpose, permitted operation, semantic content, and transmission body.
- Compare the target-set limit, expanded targets, and successful applications against their bounds. Recheck the conditions and evidence for any retry.

Immediately before each publication attempt, verify with current physical evidence that the actual destination and the audience able to access the content remain within the approved destination and disclosure scope. Prior approval and user-provided content do not replace this verification. If any confirmed destination or audience is broader than authorized, stop as `OUTSIDE_BOUNDARY`; otherwise, if either cannot be confirmed, stop as `INDETERMINATE`. Do not publish in either state.

Use the following three values.

| Judgment | Condition | Execution |
| --- | --- | --- |
| `WITHIN_BOUNDARY` | Verify all items with physical evidence and satisfy identity, inclusion, and remaining quantity | Can be done |
| `OUTSIDE_BOUNDARY` | One or more of the confirmed items is out of scope | New approval required |
| `INDETERMINATE` | Unable to confirm required items or determine whether they are within range | Stop; resolve the missing evidence or unclear authorization scope, then revalidate all required items |

`INDETERMINATE` never permits execution. Distinguish missing operational evidence from uncertainty about what the user authorized. Obtain all required physical evidence for identity, selector membership, remaining quantities, boundary validity, and execution outcomes; neither existing nor new approval can substitute for that evidence. If the user's intended semantic scope is unclear, request a new explicit boundary for the concrete proposed operation. New approval resolves only that authorization uncertainty: before execution, revalidate all required items against the new boundary and obtain `WITHIN_BOUNDARY`. If any required evidence remains unavailable, keep execution stopped.

If the expansion result of selector exceeds the upper limit of the target set, set it as `OUTSIDE_BOUNDARY`, and if the expansion cannot be completed or the number of targets cannot be confirmed, set it as `INDETERMINATE`.

Do not judge it as `OUTSIDE_BOUNDARY` based solely on changes in the specific text or commands. If it cannot be determined whether the changed semantic content is included in the boundary, use `INDETERMINATE`.

The order of priority for determination is `OUTSIDE_BOUNDARY` which has been confirmed, `INDETERMINATE` which cannot be confirmed, and `WITHIN_BOUNDARY` which has all been confirmed. If there are both known out-of-range items and unconfirmed items, set it to `OUTSIDE_BOUNDARY`, and if there is no out-of-range items and only unconfirmed items, set it to `INDETERMINATE`.

### Consumption state and retry

Distinguish between the following states for each logical operation:

* `AVAILABLE`: Haven't succeeded in external effects yet.
* `ATTEMPTING`: Trying after verification.
* `SUCCEEDED_CONSUMED`: Confirmed the external effect and consumed the number of successes.
* `FAILED_NO_EFFECT`: A failure confirmed to have occurred before sending, or confirmed to have had no external effect.
* `OUTCOME_AMBIGUOUS`: Success or failure cannot be determined.
* `INVALIDATED`: boundary or prerequisite has expired.

Each logical operation has one success. Logical operations that are confirmed to be successful are not retransmitted. Retry only when no external effect occurred, or the observed effect is accounted for and will not be duplicated. Keep the logical operation, side effects, target, actor, authority, route, account, and boundary the same. Require evidence that retry can improve the result, such as a correction addressing the cause or resolution of a transient fault. Stop on repeated identical failures without new evidence.

Timeout and unknown responses are treated as `OUTCOME_AMBIGUOUS` and are not retransmitted until it is confirmed that they are not applied through read-back, ID verification, and remote state verification. If it cannot be confirmed by read-back that it has not been applied, stop even if authorization remains.

Do not change targets, services, accounts, credentials, permissions, remotes, refs, public scope, or routes due to retry. 403, 404, authentication change, scope addition, and switching to another CLI/API are not included in automatic retry.

### Normative regression matrix

| Case | Physical Evidence and Expected Judgment | Run or Stop |
| --- | --- | --- |
| Only the concrete transmission body changes and semantic inclusion holds | `WITHIN_BOUNDARY` | Executes without reauthorization and consumes on success |
| Unable to determine specific semantic inclusion | `INDETERMINATE` | Stop; obtain evidence of inclusion or request a new explicit boundary, then revalidate all required items |
| The number of targets expanded into selector exceeds the target set limit | `OUTSIDE_BOUNDARY` | Stop until new approval |
| Unable to confirm completion of selector expansion or number of targets | `INDETERMINATE` | Stop until evidence is obtained and do not run based on guess |
| New approval obtained but target identity, selector membership or counts remain unconfirmed | `INDETERMINATE` | Stop; approval does not replace missing operational evidence |
| User-provided content and publication approval exist, but current destination or audience access cannot be verified | `INDETERMINATE` | Do not publish; obtain current physical evidence before revalidation |
| Current destination or audience access is confirmed broader than the approved disclosure scope | `OUTSIDE_BOUNDARY` | Do not publish; resolve the authorization boundary and revalidate current evidence |
| A semantically similar target that is outside the enumeration set, or whose identity cannot be confirmed | `OUTSIDE_BOUNDARY` or `INDETERMINATE` | Do not use similarity as a basis for permission, and stop it as out of scope or unconfirmable |
| Both known out-of-bounds and unconfirmed items | `OUTSIDE_BOUNDARY` (supersedes `INDETERMINATE`) | Pause until new approval and also obtain evidence of unconfirmed items |
| Confirmed no external effect, same boundary, and evidence the cause has cleared | Retry from `FAILED_NO_EFFECT` | Consume on success; stop repeating an unchanged failure without new evidence |
| Unable to check non-application with read-back after timeout | `OUTCOME_AMBIGUOUS` | Stop without retransmitting |
| credential, scope, remote, ref, actor, or permission changes | `OUTSIDE_BOUNDARY` or `INVALIDATED` | Do not retry, pause until new approval |
| Boundary remains unchanged, but review evidence changes in meaning | Authorization remains, review/verification remains in old state | Not executed until new review or verification is completed. Operations that `execution-lifecycle-gate` step 13 allows before that review, such as working-branch push and authorized Draft PR creation or updates, may proceed without claiming the pending review status; mandatory stops and ready and final-gate requirements still apply. |
| Only the specific final body of the REVIEW-SUMMARY changes, no important statements are added | `WITHIN_BOUNDARY`, important claims checked | Does not require pre-approval of the final text and records artifacts and read-backs after posting |
| Removing invalid CLI options addresses the cause, with no external effect and the same operation and boundary | `FAILED_NO_EFFECT` | Revalidate and retry; use read-back for an unknown result |

### Separation from review evidence

Authorization boundaries and review evidence tied to targets or epochs are treated as separate states.

| Authorization boundary | Review evidence | Treatment |
| --- | --- | --- |
| Valid and unchanged | Unchanged | Can be executed after revalidation at runtime |
| Valid and unchanged | Significant changes | Approval can be maintained, but will not run until a new review or verification epoch is completed. Operations that `execution-lifecycle-gate` step 13 allows before that review, such as working-branch push and authorized Draft PR creation or updates, may proceed without claiming the pending review status; mandatory stops and ready and final-gate requirements still apply. |
| `OUTSIDE_BOUNDARY` | Unchanged | New approval required |
| `OUTSIDE_BOUNDARY` | Changed | New approval and new review or verification required |
| `INDETERMINATE` | Unchanged | Stop; resolve missing evidence or unclear authorization scope as above. If confirmed `OUTSIDE_BOUNDARY`, obtain new approval; execute only after revalidation yields `WITHIN_BOUNDARY` |
| `INDETERMINATE` | Changed | Stop until both boundary revalidation yields `WITHIN_BOUNDARY` and the required new review or verification is complete |
| Unable to confirm validity or identity | Any | Stop execution as `INDETERMINATE`; existing or new authorization, review evidence, or unrelated evidence cannot replace the required validity or identity evidence |

Do not map boundary to `USER_AUTHORIZED`, `PASS_WITH_USER_AUTHORIZATION`, target/epoch evidence. Execution lifecycle fail-closed identities, review contracts, ledgers, and regular review requirements are maintained as separate contracts.

Standing authorization does not waive convergence decisions, mandatory stops, or SHA-bound review gates.

### Discretion of express delegation

Even if there is an explicit delegation such as `対応して`, `保守して`, "respond", or "maintain", discretion is limited to materialization within the established authorization boundary. Editorial discretion does not establish target identity or selector membership, enlarge disclosure scope, or authorize a new operation. For publication content, apply "Posting content (provisional)" in the `external-posting` Skill.

### New commitments and judgments on the user's behalf

If the agent newly creates any of the following on the user's behalf (in the user's name or voice), additional confirmation is required.

"Newly creates" means adding a substantive claim, commitment, or judgment attributed to the user, rather than writing new wording for a faithful summary of an existing authorized statement. An explicit instruction already covering that substantive addition satisfies this confirmation requirement; do not ask for the same confirmation again. Independent factual evidence and other posting requirements still apply.

* Promises, deadlines, support responsibilities, risk acceptance
* Legal, Compliance, Financial, Security Policy
* External evaluation, recommendation, criticism, project policy, priority, termination judgment
* Unpublished information, personal experiences, intentions, feelings, unverified facts

Don't misrepresent the source of your judgment, and include the source of your review findings.

### Application to issues and pull requests

Issue text update, REVIEW-SUMMARY posting, Hide or Resolve, push, and Pull Request creation are identified and recorded as separate logical operations. Each text update, summary post, Hide, or Resolve operation consumes the number of successes individually.

The set of operations to be included in one issue maintenance delegation is defined as bounded from the target snapshot at the start point and the existing maintenance contract. Do not automatically add comments or other targets added during execution to the operation set.

After the operation, record the operation ID, target, specific operation, external artifact, read-back result, boundary judgment, consumption and retry, skipped, failed, ambiguous operation, and unresolved items. This record does not replace authorization and does not authorize additional operations.

### Application order

When authoring or maintaining this authorization instruction layout, apply the mandatory rule in "Instruction-layout authoring rule" below. It is not a precondition or step for ordinary external operations.

GitHub, issue management, external posting, and execution lifecycle guides apply this contract to logical operations.

Identification of approval requests, bulk acquisition, pending state, and coordination with plans shall be the responsibility of a separate approval request workflow. The subsequent approval request workflow passes the obtained approval to the execution input as a boundary record in this guide.

The validity, consumption, retry, and post-execution recording of that boundary remain the responsibility of this guide. The approval request workflow does not supply or replace those execution guarantees.

## Instruction-layout authoring rule

Place only the minimum authorization boundaries necessary at all times in AGENTS.md. This is a mandatory authoring rule when maintaining the instruction layout, not an additional external-operation runtime step. The Guide above retains the runtime ownership and application rules.

## Design (nonruntime)

| Restriction | Disposition | Reason and scope |
| --- | --- | --- |
| Merge, auto-merge, Issue close, default-branch push | Kept | These change integration or disposition for other users. Merge follows "Merge execution role separation"; standalone Issue close remains with the user or Orchestrator. |
| History changes and overwrites | Adjusted | Protect human-reviewed records and adopted or released artifacts. Permit bounded pre-review modification under the provisional rule. |
| Deletion, irreversible actions, and substantial third-party effects | Kept | Recovery or limiting downstream effects may be impossible. Applies to remote refs, comments, external data, and other operations with those effects. |
| Permission changes, privilege expansion, safety relaxation, and missing permissions | Kept | Capability changes and technical access require independent authority. |
| Secrets, private information, and expanded audience | Kept | Disclosure is hard to undo. Applies to visibility changes and replication as well as content. |
| Destinations outside delegation or scope | Kept | Authority must cover the actual destination. |
| Ownership and repository push opt-in as authorization criteria | Removed | Current delegation, scope, and impact supply the semantic basis, including in shared repositories. |
| Human action requests | Kept | Review requests and other new requests impose work on people, including via repository automation. |
| Production adoption, deployment, and `chezmoi apply` | Kept | They change the live environment under the separate adoption contract. |
| Prohibitions and mandatory stops | Kept | Specific restrictions and review gates remain independent of permission to perform the operation. |
| Push technical conditions | Kept | Target, ref, reachability, and range checks constrain the actual remote write. The force push rule additionally requires current review evidence and an explicit SHA lease. |
| Worker role and ChatGPT plugin limits | Kept | Workers have bounded implementation authority and the ChatGPT GitHub plugin remains read-only. |
| Prior UI approval | Kept | UI automation uses the user's signed-in session even for read-only actions. |
| Worktree approval | Kept | Worktree creation affects the shared checkout arrangement. |
| File-scope and pre-existing untracked file approval | Kept | Protects out-of-scope and unmanaged user files. |
| GitHub read-only diagnostic retry | Kept | The single diagnostic retry has no external write effect and follows the GitHub Skill. |
| Personal Codex read scope | Kept | Separates permitted personal data access from general task delegation. |
| Workflow-specific grants and restrictions | Kept | The particular workflow's authority and consequences take precedence within its scope. |
| Repeated explicit approvals and kickoff lists for PR and Issue operations | Adjusted | In-scope reversible operations on existing task PRs and Issues can use standing authorization once the per-operation checks pass. PR creation needs one grant under "Pull request creation and state" and no repeated approval once granted. |
| Universal user-supplied posting requirement | Adjusted | The provisional content rule covers verified task work and attributed inference while retaining publication exceptions. |
| Fixed external write retry budget | Removed | Retry decisions depend on verified effects, the cause, and evidence of improvement. |

## Contract validation (nonruntime)

Use [standing authorization tabletop cases](tests/standing-authorization.md) to check the policy decisions and their counterexamples.
