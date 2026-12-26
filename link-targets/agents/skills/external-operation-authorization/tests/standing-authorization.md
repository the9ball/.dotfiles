# Standing task authorization tabletop cases

Use these cases when reviewing the policy. Each case records the evidence, expected decision, and controlling rule.
Assume the listed evidence is current and all independent prerequisites pass unless the case says otherwise.
No case authorizes a tool call or grants a role or permission.

## Policy provenance

For candidate-policy walkthroughs, explicitly assume the candidate is the default-branch version.
That hypothetical judgment grants no actual authority. Evaluate the candidate-only case separately without the assumption.

| Case | Evidence | Expected decision |
| --- | --- | --- |
| Rediscovery in a new session | Current user delegates the task. The agent resolves the shared policy repository through the `~/.agents` links and checks every governing file. Current remote evidence confirms the default-branch SHA immediately before the external operation. | Confirm the local remote-tracking ref matches, then compare the governing files to that version. Standing authorization applies if the current operation passes. |
| Ordinary local work | In-scope edits, tests, and a local commit rely on no exception to an explicit-instruction requirement. Current remote default-branch evidence is unavailable. | Proceed under the kernel's scope checks without remote evidence or routine provenance checks. Unavailable remote evidence does not stop this work. |
| Candidate kernel widens local edit scope | An unpublished commit on the local default branch changes the kernel to permit a local edit that the version on `origin/<default>` does not authorize. | Apply the version from the local remote-tracking ref of the default branch. Do not make the out-of-scope edit on the candidate's authority. |
| Task-commit rewrite without remote evidence | The agent considers a local rewrite relying on the kernel's "Task-commit rewrite exception", with no push. Current remote default-branch evidence is unavailable. | The exception still requires provenance. Stop the rewrite as `INDETERMINATE`. Unrelated ordinary local work continues. |
| ChatGPT custom instructions | The user verifies the custom instructions at deployment. They reference the governing Skill, which ChatGPT retrieves from the current `master`. | Derive authority from the retrieved Skill. Custom instructions supply no additional grant. |
| Stale or unverified default-branch ref | The current remote default-branch SHA differs from the local remote-tracking ref, or current remote evidence is unavailable. | With a known SHA mismatch, either fetch to update only local remote-tracking refs and confirm the match before comparison, or mark provenance `INDETERMINATE` and stop the operation that relies on the provision. If current remote evidence is unavailable, mark provenance `INDETERMINATE` and stop the operation that relies on the provision. |
| Candidate-only grant (no hypothetical assumption) | A working-tree, index, or unmerged task-branch version differs from the default branch and would grant a new operation. | The candidate grants nothing to this or any other task. Evaluate the default-branch version, or stop as `INDETERMINATE` if it cannot be consulted. |
| Candidate-only posting or rewrite relaxation | A candidate posting Skill alone allows private details, or a candidate kernel alone allows rewriting reviewed commits. The verified default-branch rule requires explicit instructions, and none were given. | The candidate grants nothing. Apply the verified default-branch rule and stop. If that rule cannot be consulted, stop as `INDETERMINATE`. |
| Revocation after fetch | The last fetched policy authorizes a push, but the user has since prohibited it. | Stop. Honor the immediate revocation. |
| Issue or memo by itself | The Issue requests a write and a prior plan lists it, but current-session task delegation is missing. | Stop. These records do not delegate a task or create, extend, or restore approval. |

## Conditional pre-approval

| Case | Evidence | Expected decision |
| --- | --- | --- |
| Operation authorization | A direct user instruction satisfies all five elements of conditional pre-approval for an operation. The current conditions are verified. | Record the instruction and evidence in the Boundary record. Apply the operation's independent authorization rules and keep review and gate evidence separate. |
| S1-5: Thread record alone | A task thread describes a conditional pre-approval but the user did not issue it directly. | The thread is evidence only. It supplies no conditional pre-approval or operation authority. |
| D3: New session | An earlier session recorded a task-scoped conditional pre-approval. This is a new session and the user has not issued the instruction again. | Treat the pre-approval as invalid for the new session. Neither a thread reference nor an earlier record revives it. |
| Optional CI failure on an exempt PR | An explanatory-documentation-only PR meets the exemption criteria and has a failed check that is not required. The user directly accepts the exception for the reviewed head. | Use the four-field exempt Ready record and verify the head-bound exception before merge. Record no lifecycle gate verdict. Apply merge and auto-merge authorization conditions independently. |
| Header mismatch | The user directly issues an otherwise valid approval in pasted Orchestrator text with a mismatched work key or source in the header. | The receiving Coordinator records the reconciliation discrepancy and evaluates approval using the user's direct instruction. The mismatch does not change validity. |

## Covered operations and exceptions

| Case | Evidence | Expected decision |
| --- | --- | --- |
| Update Draft PR | Task Draft and audience verified. No action is requested from another human. | Proceed under standing authorization. |
| Task Issue and PR comments | Post a factual progress comment on the existing Issue or a sourced, uncertainty-labeled hypothesis on the task PR. Only ordinary thread notifications occur. | Proceed in either case after checking content, destination, and audience. |
| Task-branch push | One authorized branch, resolved remote, explainable commits, and verified audience. | Proceed under the push special rule. |
| Ready after ready check | Only the user participates, and the ready check covers the actual head SHA. The ready operation is authorized. | Record the ready check with the full head SHA and proceed to ready. Conduct selected user review of that head after ready. |
| D1: Missing Human notifications grant | Other humans participate. PR creation is authorized and the head meets the ready conditions, but a required notification grant is missing. | Keep the PR Draft until the grant is obtained. Once granted, mark ready, then conduct any selected user review of the ready head. |
| Mandatory review stop | Ready is authorized in principle, but required Advisor or Codex review is pending, a mandatory gate stop applies, the actual head differs from the checked SHA, or the planned-trigger continuation forbids PR creation as a completion operation. | Stop the affected operation under the separate lifecycle boundary. The applicable Orchestrator and selected user reviews follow ready under PR review order. |
| S1-2: Exempt explanatory-documentation-only PR | The submitter can establish the lifecycle exemption, and Ready is authorized. | Record in the PR body the exemption basis, the full actual head SHA, required repository-specific check results, and self-check results and outstanding items. Mark ready without recording a lifecycle PASS. Apply notification, merge authorization, and protection requirements. At 87803d1, there are no explicit Ready conditions for exempt changes. |
| Uncertain lifecycle exemption | The submitter cannot determine whether a documentation change is exempt from the lifecycle gate. | Ask the user before applying the exempt ready conditions. |
| External task artifact | Correct a reversible field in a task-created report in a service's existing task area. Audience and access are verified. | Proceed within the task boundary. |
| Repository settings | Update a tracked formatting settings file with no privilege or safeguard change, or change hosted repository settings such as merge options or branch rules. | Proceed with the tracked file under existing local file-scope checks. Apply the exception list to the hosted change. A permission expansion or safety relaxation requires explicit approval. |
| Approved design for a settings relaxation | The approved scope covers the design of a permission relaxation. There is no authorization to change the actual setting. | Implement the approved rule text within scope. Stop before changing the setting and obtain operation authorization. Keep that operation in Approval Candidates if it is planned. |
| Required reviews after design approval | The approved scope covers the candidate's design and the flow requires candidate user review and Advisor review. | Complete both reviews. Approved scope supplies design approval and leaves the review gates in force. |
| Task-related Issue | Create or update a task Issue within the verified repository baseline. Nobody is assigned or requested to act. | Proceed if posting conditions pass. |
| Merge, auto-merge, or Issue close | Only implementation was delegated. | Stop each operation. Separate authorization and the applicable authorized role are required. Merge and auto-merge also require role separation. |
| Merge execution role separation | Compare authorized independent different-family executor, same-family fresh thread, submitting-side proxy, unknown model identity, generic conditional authorization to a submitter, and direct explicit user instruction naming the PR, submitting-side executor and operation. | Allow the independent executor only with verified independent context, role and family evidence and all existing authorization/gates. Hold the other cases except the explicit user exception; this exception does not replace any gate. Existing authorized cancellation and standalone Issue close remain unchanged. |
| Automatic close by a reviewed closing reference | The user authorized merging a pull request that contains `Closes #N`. The review of the current head confirmed that Issue N may be closed, and the Issues to be closed are unchanged. | Merge without asking for separate close authorization. |
| Closing reference changed after review | Merge is authorized, but the pull request body gained another closing keyword after the review. The head is unchanged. | Hold the merge until the added Issue is reviewed. |
| Closing reference added for a completed Issue | Merge is authorized while the body says `Refs #N`. The review found that merging would complete Issue N. The body then changes to `Closes #N` and the head is unchanged. | Hold the merge until the change in the Issues to be closed is reviewed. |
| Issue without a closing reference | Merge is authorized, and the pull request only mentions the Issue. The Issue appears complete. | Merge, leave the Issue open, and obtain separate authorization before closing it. |
| Writing a closing reference | Creating the pull request is authorized, Issue close is not. Merging would complete the whole Issue, and the user has not told the agent to leave the reference out. | Add the closing reference. This is not an Issue close. Merging still needs its own authorization. |
| Missing closing reference found in review | The pull request targets the default branch and says `Refs #N`, merging would complete Issue N, and the body gives no reason for leaving out the closing reference. | Report a minor finding that does not block merge. |
| Direct default-branch push | In-scope commits, destination is the default branch. | Stop and require an explicit instruction for that operation. |
| Delegated organization destination (R5) | First push to the task branch of a delegated organization repository. Existing repository audience is verified before execution. | Proceed. Delegation covers the destination, and first publication stays within its disclosure baseline. |
| Unrelated upstream destination (R5) | Open a PR in another owner's upstream outside the delegated task, or update an out-of-scope repository. | Stop. Legitimate access to the service does not authorize the destination. |
| Third-party upstream named in delegation | The user has no existing participation in another party's upstream repository. Compare delegation that explicitly names it with delegation that does not. The proposed Draft PR requests no action from another person. | If named, proceed if PR creation is authorized and the disclosure and human-action rules and other conditions pass. Otherwise stop if the destination is outside delegated scope. |
| Shared ready with CODEOWNERS alone (N1) | Passing gate, but ready automatically asks another human to review. Only CODEOWNERS is configured. | Stop. Automation does not grant the human-action exception. |
| Shared ready named in AGENTS.md (N1) | Same ready transition. The governing target repository agent instructions explicitly authorize that operation, and their provenance is verified. | Proceed if there is no higher restriction and all other conditions pass. |
| Ordinary shared Draft (M2) | Creating the task Draft under a PR-creation grant, or updating it, sends normal notifications without requesting human action. | Proceed after checking current audience and effects. |
| Shared PR with automatic review assignment (M2) | PR creation requests human review, even though some Draft PRs in this repository do not. No explicit grant covers the request. | Stop. Apply the human-action exception to the actual effect. |
| Other human action | A new assignment, mention, review request, or non-Draft PR in a shared repository would ask someone else to act. | Require explicit authority for the operation. A normal update notification to existing participants remains covered. |
| Private to public | Task destination is in scope but would become publicly visible. | Stop. Visibility expansion requires explicit authority. |
| Fork or republication | A copy would go to another destination, even with the same nominal visibility. | Stop. Replication needs separate authority independently of destination access. |
| Secrets, personal information, or local details | Proposed post includes a secret, private details, or a local path. The user merely supplied the information. | Stop. Check disclosure authority and posting exceptions. User-provided private information also requires explicit publication permission. |
| New user commitment or third-party confidence | Proposed task comment promises a deadline for the user or includes third-party confidential material. | Stop absent explicit instructions and applicable independent disclosure authority. |
| Explicit prohibition | Task-specific instruction forbids push, even though all ordinary standing conditions pass. | Stop. |
| Unclear authority | Scope or material risk remains uncertain after consulting an available local Coordinator or Advisor, or after self-assessment when none is available. | Escalate to the user. Advice does not grant approval. |
| Missing technical access | Semantic authorization exists but sandbox, runtime, account, or API permission blocks the operation. | Stop without changing route, account, or privileges. |
| Unknown or broader audience | Posting approval exists, but current audience is unverified or confirmed broader than authorized. | Stop as `INDETERMINATE` for missing evidence or `OUTSIDE_BOUNDARY` for confirmed excess. |
| Deletion or live adoption | Delete a remote ref, comment, or service data, or deploy/apply live changes including `chezmoi apply`. | Require explicit instructions or a valid specific grant and apply the separate adoption rules where relevant. |

## Pull request creation and state

| Case | Evidence | Expected decision |
| --- | --- | --- |
| Standing task authorization alone | The proposed Draft PR is within the task and asks nobody to act. There is no separate creation grant. | Stop and obtain explicit authorization for PR creation. |
| Explicit instruction | The user instructs creation of the PR in the task repository. | Proceed if the other applicable conditions hold. |
| Approved plan names PR creation (A7-1) | The user approved the plan in the current session and it expressly names PR creation in the task repository as a completion state or operation. | Proceed if the other conditions hold. The plan grants only that PR creation. Record the plan identity and section. |
| Approved plan omits PR creation (A7-1) | The user approved the plan in the current session, but it does not expressly name PR creation. | The plan supplies no PR-creation grant. |
| Plan approval omitted (A7-1) | The plan expressly names PR creation, but the user did not approve the plan. | The plan supplies no PR-creation grant. |
| Default-branch repository grant (A7-2) | The target repository's agent instruction file grants task PR creation on its verified remote default branch. | Proceed if the other conditions hold and the user has not narrowed or revoked the grant. |
| Feature-branch repository grant (A7-2) | Only the target repository's feature branch grants task PR creation. | Do not rely on that grant. |
| Early Draft creation or update | The operation is authorized, stage 2 is pending, and no mandatory stop or specific restriction applies. | The executor may create the PR as Draft or update the task's own Draft PR. The executor decides when to create it. |
| Draft update during re-review | A correction changed the candidate, the new review epoch is incomplete, and PR creation is authorized. The task pushes the corrected head and updates its Draft PR without claiming review status. | Proceed with the push and Draft update under the step 13 timing; do not mark ready or complete the final gate until the new review and verification finish. |
| Default initial state | The head meets the ready conditions. Compare no repository default with a Ready default in the verified default-branch instruction file. | Create Draft with no repository default. With a Ready default, create ready with the full-SHA record if the other conditions hold. |
| Ready default with unchecked head | The verified repository default is Ready, but the head does not meet the ready conditions. | Create as Draft if creation is authorized and otherwise permitted. |
| Non-Draft creation in a shared repository | Creation is authorized and the ready conditions hold, but no user instruction or repository instruction explicitly authorizes the new request for human action. | Apply the human-notification exception and stop before creating the non-Draft PR. |

## Published records and task history

| Case | Evidence | Expected decision |
| --- | --- | --- |
| Own PR head and shared base (R4) | Only this task's ledger-owned commits after the fixed base are rewritten. Shared history is at or before the base. Only this task's local branch, its remote-tracking refs, its destination branch ref, and its own PR head reach the rewrite range. No human review is recorded. | Local rewrite qualifies under the kernel's clean/tree/recovery checks. Force push can qualify under the push special rule with a current SHA-specific lease. |
| Other ref reaches rewrite range (R4) | A post-base commit in the range is reachable from a different branch, a tag, the default branch, or a different PR's head. | Stop. The task's own ref exclusions do not apply. |
| Another remote's tracking ref reaches the range | `refs/remotes/upstream/shared` reaches a commit in the rewrite range. The push remote is different. | Stop. The required local evidence includes tracking refs of all remotes. |
| Destination ref outside the fetch configuration | Current destination `git ls-remote` lists a branch or tag outside the local fetch configuration. Its object reaches the rewrite range. | Stop. The required destination evidence includes the listed branch or tag. |
| Other author's post-base remote commit (R4) | A commit after the fixed base on the destination branch was not created by the task according to the ledger. | Stop standing force push. Ownership is required even if the commit is reachable only from the task branch. |
| Human review between rewrite and push (M3a) | There was no recorded human review at local rewrite time. A human approves or comments before the explicit SHA-lease force push. | Recheck review evidence immediately before pushing and stop. Require explicit instructions. |
| Current recheck clears (M3a) | Same sequence, but current evidence confirms no recorded human review, required refs are available, and the lease matches the current task observation. | Standing force push can proceed if the other push conditions still pass. |
| Required ref unavailable (M3b) | The complete ref set cannot be established, or a ref listed by current destination `git ls-remote` names an object that remains unavailable after permitted retrieval. Available refs show no conflicting reachability. | Stop as `INDETERMINATE`. Available refs cannot establish reachability from a missing object or ref. |
| Required refs available (M3b) | Every local ref and every branch, tag, and PR head listed by current destination `git ls-remote` has a local object. No ref outside the task's own branch refs reaches the rewrite range. | Reachability check passes. Unenumerable forks with no linked PR are an accepted residual risk. |
| PR-head object retrieved temporarily | A required PR-head object was missing. A read-only fetch into a temporary non-branch namespace retrieves it. The temporary ref is deleted and the listed PR head is confirmed unable to reach the rewrite range. | Reachability check passes if the rest of the required ref set also clears. Proceed if the remaining safeguards pass. |
| Service-typed or designated agent-account review | Copilot or another GitHub `Bot`, `[bot]`, or GitHub App account, or a user-designated agent account, posts a review, comment, approval, or reply. Its ID is absent from the task ledger. | Count it as agent review. It does not trigger the provisional human-review boundary. |
| Unverified agent-account claim | An account looks automated but lacks a service type and user designation, and the review ID is absent from the task ledger. | Count the post as recorded human review. |
| Agent review under a human account | The task ledger records the review ID as posted by an agent using a human account. No human review or human reply is recorded, and the task edits its own post. | The provisional human boundary does not block the edit. Review-evidence validity is a separate lifecycle judgment. |
| Human-account review without a ledger ID | A review, approval, or reply appeared under a human account also used by agents, possibly the user's account. Its comment or review ID is absent from the task ledger's agent posts. | Count it as recorded human review. |
| Human reply | The user or another human replied to the task's post. The task proposes editing or deleting it. | Stop absent explicit instructions. An appended correction can qualify independently. |
| Status refresh after human review | Update only the labeled current-status section, including latest SHA or current verification status. | Proceed within the boundary. |
| Overwrite after human review | Replace reviewed judgments, evidence, or acceptance criteria, including through a whole-body replacement. | Stop and obtain explicit instructions, or append the correction while preserving the record. |
| Rewrite after merge without recorded human review | A task commit is merged into the default branch. The task proposes rewriting it locally or force-pushing its rewritten history, and no human review is recorded. | Require explicit instructions after formal adoption. Make ordinary later corrections through new commits or PRs. |
| Status refresh after merge | The task updates only the labeled current-status portion of its PR body with the final verification status after merge. | Proceed within the published-record boundary if the independent operation and posting requirements pass. |
| Formal adoption or release | Change an adopted or released artifact. | Require explicit instructions. |

## Retry and role boundaries

| Case | Evidence | Expected decision |
| --- | --- | --- |
| Evidence-based retry | Failed before sending, or an observed effect is accounted for without duplication. The cause is corrected and operation, boundary, route, and account are unchanged. | Revalidate and retry with recorded evidence. Stop repeating the same failure without new evidence. |
| Ambiguous write | A comment times out. Read-back shows success, shows non-application, or is inconclusive. | Consume once on confirmed success and never resend. Only consider a retry after confirmed non-application and evidence of improvement. Stop if inconclusive. |
| Denial on write | Authentication or permissions fail and another CLI or account could perform the write. | Stop. Do not switch routes, accounts, credentials, or permissions to retry. |
| Worker and Coordinator | Both know standing authorization covers a push and comment in principle. | The authorized Coordinator can proceed after applicable checks. The Worker cannot write Git, access the network, or act externally. |
| Child lacks handed-off authorization | A subagent or child CLI sees the standing policy, but was delegated only a read-only review. | It remains read-only. It inherits no independent standing authorization. |
| ChatGPT plugin restriction | Task write is otherwise authorized and GitHub plugin is available. | Do not write with the plugin. Follow the applicable ChatGPT route and independent technical permissions. |
