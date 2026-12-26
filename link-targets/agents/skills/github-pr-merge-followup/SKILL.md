---
name: github-pr-merge-followup
description: Use in a repository that has adopted this workflow (root AGENTS.md declares github_pr_merge_followup: enabled) when an agent creates a pull request or updates its body, so the required Issue mapping section and, for an issue the pull request completes, the correct closing keyword are included, and when the user asks an agent to merge a pull request there, so the related issue is checked before the merge, closed by the reconciled auto-close trigger included in the merge decision, and updated afterwards as part of the same merge task. Covers the Issue mapping section, closing-keyword responsibility, pre-merge checks, confirming the merge actually landed, and idempotent post-merge issue follow-up. It does not authorize merging by itself, nor closing an issue without such a trigger; those follow the existing rules. Not for reviewing pull requests or for merges the user performs themselves.
metadata:
  short-description: Merge a PR and follow up its related issue
---

# GitHub PR merge follow-up

When a repository has adopted this workflow, an agent creating a pull request there, or updating its body, includes the Issue mapping below and writes the closing keyword correctly as below, and when the user asks an agent to merge a pull request there, the related issue's post-merge update is treated as part of the same task instead of waiting for a separate instruction, as is its automatic closure by a closing trigger that was part of the pull request the merge decision was based on and that passes the pre-merge reconciliation below. GitHub service operations follow the `github` Skill; authorization boundaries and write outcomes follow `external-operation-authorization`, and comment content follows `external-posting` when those responsibilities arise.

## Repository adoption

A repository has adopted this workflow only when the tracked `AGENTS.md` at its root explicitly declares `github_pr_merge_followup: enabled`, verified on the current remote default branch under "Policy provenance" in `external-operation-authorization`; record the declaration's source revision. Without that declaration this workflow does not apply: no Issue mapping is required and no issue follow-up is bundled into a merge. A duplicate, conflicting, invalid, ambiguous, or unverifiable declaration also leaves the workflow unapplied until resolved. A candidate that introduces or changes the declaration is evaluated under the pre-change contract, so it never adopts the workflow for itself. The declaration grants no merge or issue-close authorization.

This skill grants no merge authorization. Merge and auto-merge require the user's explicit or conditional instruction for the task or an applicable specific grant under `external-operation-authorization`. Issue closure needs no separate authorization only in one case: GitHub auto-closes the issue through a closing trigger that was already in the pull request state the merge instruction or final-gate decision was based on, unchanged since that decision, and that passes the pre-merge reconciliation below; that closure is part of the merge decision itself, including the strictly limited manual close of that exact issue under "After merging" if the auto-close does not fire. A trigger added or changed after that decision is not included: stop, report it, and wait for a renewed merge decision. Every other close — a manual close without such a trigger, closing an additional issue, or reopening an issue — requires an explicit or conditional instruction or an applicable specific grant; a merge request alone and confirmed completion alone authorize none of them. Without a reconciled trigger or such authorization, leave the issue open and report that closure is pending authorization. This skill only fixes how an authorized merge is checked beforehand and followed up afterwards.

## Issue mapping in the pull request body

In an adopting repository, a pull request an agent creates must carry an issue reference in this form:

```md
## Issue mapping

| Repository | Issue | Relation | Completion | Scope |
|---|---:|---|---|---|
| owner/repo | 26 | implements | complete | Whole skill implementation |

Evidence:
- What changed
- Test results
```

- `Repository` is always `owner/repo` form; a bare issue number is not a complete identity.
- `Relation` is `implements`, `partial`, or `related`. Automatic follow-up targets the `implements` issue, in principle exactly one. `partial`, `related`, and other-repository rows are reference information and are never closed under this workflow; the author attaches no auto-close trigger (closing keyword or Development-section manual link) to them, and if GitHub would auto-close one anyway, the pre-merge check below stops the merge.
- `Completion` states how much of the issue this pull request completes: `complete` for the whole issue, `partial` otherwise. It is the author's claim, not proof; the completion judgment below still applies.
- A pull request without an Issue mapping is not merged by an agent under this workflow; report that instead of guessing the related issue.
- Writing the closing keyword correctly is the pull request author's responsibility. When an agent creates a pull request or updates its body and the mapping is `implements` with `Completion` `complete` for an issue that may be closed, the body must carry a correct closing keyword (for example `Closes #26`) targeting exactly that issue. For `partial` completion, a `partial` or `related` relation, or an issue that must stay open, attach no auto-close trigger at all; use a plain reference instead. A missing or wrong keyword is an author-side defect to fix before merging, never something to compensate for with a manual close after merging.
- `Fixes` / `Closes` and similar keywords, and issues linked manually in the pull request's Development section, are GitHub auto-close triggers, not proof of completion. Their presence never replaces the completion judgment or the trigger reconciliation below.

## Before merging

- For a change subject to `execution-lifecycle-gate`, satisfy its final gate for the current head first, under "PR review order" in that Skill, before merging or setting auto-merge. This workflow neither replaces the ready check, the post-ready reviews, user acceptance, or the final gate, nor reorders them; the issue checks below are additional pre-merge conditions, and a head change after the final gate returns the change to that order.
- Fix the target pull request and repository uniquely, and identify the related issue from the Issue mapping.
- Read the issue body, its checklist items, and its completion conditions. Judge completion by implementation state, not by checkbox state: an unchecked item that merging this pull request would satisfy does not block the merge or a reconciled auto-close, and is checked off in the follow-up below. What blocks is an item that would still be unsatisfied after this pull request merges.
- Determine every issue GitHub would auto-close when this pull request merges into the default branch: closing keywords in the pull request body and in the actual commits being merged, plus issues linked manually in the Development section (for example via `closingIssuesReferences`), including issues in other repositories. Reconcile that full set against the Issue mapping, the completion judgment, and the trigger set fixed in the pull request state the merge decision was based on. The auto-close is part of the merge decision only when the full set is exactly the `implements` issue, the body carries the correct closing keyword for it, completion is confirmed, and no trigger was added or changed after that decision. If any auto-close target cannot be determined, is outside the mapping, lacks confirmed completion, or rests on a trigger added or changed after the merge decision, do not start the merge; fix the trigger or mapping first, or report and stop. The same applies when the issue is complete and may be closed but the correct keyword is missing, and when a trigger is attached to a `partial`, `related`, or must-stay-open issue: fix it before merging instead of planning a manual close afterwards. An unintended auto-close, or a missing intended one, is the ambiguity that blocks the merge itself.
- Ordinary ambiguity that does not affect the completion judgment or the trigger reconciliation does not block the merge: leave the affected checklist items incomplete and report them. A case that needs strict verification is not merged by an agent under this workflow at all.
- Confirm the current state of the pull request, the issue, and existing follow-up comments, so a rerun can tell what is already done.

## Confirming the merge landed

Merge completion means the pull request actually reached `MERGED` into its base branch, with `mergedAt` or the merge commit confirmed. Enqueueing in a merge queue, enabling auto-merge, and waiting in a queue are not completion. Do not start follow-up until completion is confirmed, then re-read the issue so GitHub's auto-close and any other updates are reflected before acting.

## After merging

- Update checklist items that the merged change demonstrably implements, and update the issue body where it now differs from what was merged.
- Post one comment summarizing what was done, with a link to the merged pull request. Include the fixed marker `<!-- github-pr-merge-followup: owner/repo#PR -->` with the actual repository and pull request number; if a comment with the same marker already exists, do not post another.
- If GitHub auto-closed the reconciled issue, do not repeat the operation. If that exact issue is still open even though the correct trigger was in the merge decision and passed reconciliation, close it manually only when the merge into the default branch is confirmed, overall completion is re-confirmed, and the issue was never closed and reopened in between; this only executes the closure already included in the merge decision. If any of that cannot be verified, leave it open and report closure as pending authorization. Without a reconciled trigger, do not close manually to compensate for a missing or wrong keyword: leave the issue open and report the author-side defect, unless a separate explicit or conditional instruction or an applicable specific grant authorizes the close. Closing any additional issue likewise needs such authorization.
- Being auto-closed is not itself evidence of completion. If the content is actually incomplete, report that and do not reopen automatically.

## Judging checklist items

Infer each item's correspondence from the issue body, pull request body, diff, and test results. The checkbox state itself is not the judgment: an item left unchecked but demonstrably implemented by the merged change counts as satisfied, and a checked item the change does not actually satisfy does not.

- Update items that naturally correspond to the merged change.
- Leave partially done, contradicted, or undecidable items unchanged and report them.
- Inference alone is not the basis for overall completion; if the completion conditions cannot be judged, do not close.

Do not merge past an auto-close trigger when any of these holds: checklist items remain that merging this pull request would not satisfy, the pull request covers only part of the issue, several issues are related and which to close is unclear, the relation itself is ambiguous, completion cannot be judged, a trigger was added or changed after the merge decision, or the full auto-close target set cannot be determined and reconciled; fix the trigger or mapping first, or report and stop. Do not close an issue manually when it has no reconciled trigger from the merge decision and no separate close authorization, and do not reopen an auto-closed issue without such authorization. Report the situation instead.

## Idempotency and partial failure

Merges are not run concurrently, so no parallel lock is used. For reruns and communication failures, check the pull request and issue state and existing comments before acting, and confirm the result after each write. If the merge succeeded but part of the follow-up failed, report the merge success and the unfinished follow-up separately. On rerun, do not repeat completed steps; retry only the failed ones after re-checking current state.
