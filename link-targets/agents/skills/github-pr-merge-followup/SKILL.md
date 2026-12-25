---
name: github-pr-merge-followup
description: Use when the user asks an agent to merge a GitHub pull request in a repository that has adopted this workflow, so the related issue is updated and closed as part of the same merge task. Covers the required Issue mapping section in the pull request body, pre-merge checks, confirming the merge actually landed, and idempotent post-merge issue follow-up. It does not authorize merging or closing issues by itself; merge and issue-close authorization follow the existing rules. Not for reviewing pull requests or for merges the user performs themselves.
metadata:
  short-description: Merge a PR and follow up its related issue
---

# GitHub PR merge follow-up

When a repository has adopted this workflow and the user asks an agent to merge a pull request there, treat the related issue's update as part of the same task instead of waiting for a separate instruction, and its closure too when closure is authorized as below. GitHub service operations follow the `github` Skill; authorization boundaries and write outcomes follow `external-operation-authorization`, and comment content follows `external-posting` when those responsibilities arise.

This skill grants no merge or issue-close authorization. Merge, auto-merge, and issue close each require the user's explicit or conditional instruction for the task or an applicable specific grant under `external-operation-authorization`; a merge request alone does not authorize closing the issue, and confirmed completion alone does not either. Without close authorization, leave the issue open and report that closure is pending authorization. The same authorization check covers a close GitHub would perform automatically as a side effect of the merge. This skill only fixes how an authorized merge is checked beforehand and followed up afterwards.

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
- `Relation` is `implements`, `partial`, or `related`. Automatic follow-up targets the `implements` issue, in principle exactly one. `partial`, `related`, and other-repository rows are reference information and are never closed under this workflow; if GitHub would auto-close one anyway, the pre-merge check below stops the merge.
- `Completion` states how much of the issue this pull request completes: `complete` for the whole issue, `partial` otherwise. It is the author's claim, not proof; the completion judgment below still applies.
- A pull request without an Issue mapping is not merged by an agent under this workflow; report that instead of guessing the related issue.
- `Fixes` / `Closes` and similar keywords, and issues linked manually in the pull request's Development section, are GitHub auto-close triggers, not proof of completion. Their presence never replaces the completion judgment or the close-authorization check below.

## Before merging

- Fix the target pull request and repository uniquely, and identify the related issue from the Issue mapping.
- Read the issue body, its checklist items, and its completion conditions.
- Determine every issue GitHub would auto-close when this pull request merges into the default branch: closing keywords in the pull request body and in the actual commits being merged, plus issues linked manually in the Development section (for example via `closingIssuesReferences`), including issues in other repositories. Reconcile that full set against the Issue mapping, the completion judgment, and close authorization. If any auto-close target cannot be determined, is outside the mapping, lacks confirmed completion, or lacks close authorization, do not start the merge; report and stop. An unintended or unauthorized auto-close is the one ambiguity that blocks the merge itself.
- Ordinary ambiguity does not block the merge: leave the affected checklist items incomplete and report them. A case that needs strict verification is not merged by an agent under this workflow at all.
- Confirm the current state of the pull request, the issue, and existing follow-up comments, so a rerun can tell what is already done.

## Confirming the merge landed

Merge completion means the pull request actually reached `MERGED` into its base branch, with `mergedAt` or the merge commit confirmed. Enqueueing in a merge queue, enabling auto-merge, and waiting in a queue are not completion. Do not start follow-up until completion is confirmed, then re-read the issue so GitHub's auto-close and any other updates are reflected before acting.

## After merging

- Update checklist items that the merged change demonstrably implements, and update the issue body where it now differs from what was merged.
- Post one comment summarizing what was done, with a link to the merged pull request. Include the fixed marker `<!-- github-pr-merge-followup: owner/repo#PR -->` with the actual repository and pull request number; if a comment with the same marker already exists, do not post another.
- Close the issue only when it is still open, overall completion is confirmed, and close authorization (explicit or conditional instruction, or an applicable specific grant) covers it. If GitHub already auto-closed it, do not repeat the operation. A trigger is not required when completion and authorization both hold; without authorization, leave it open and report closure as pending.
- Being auto-closed is not itself evidence of completion. If the content is actually incomplete, report that and do not reopen automatically.

## Judging checklist items

Infer each item's correspondence from the issue body, pull request body, diff, and test results.

- Update items that naturally correspond to the merged change.
- Leave partially done, contradicted, or undecidable items unchanged and report them.
- Inference alone is not the basis for overall completion; if the completion conditions cannot be judged, do not close.

Do not close, and do not merge past an auto-close trigger, when any of these holds: incomplete checklist items remain, the pull request covers only part of the issue, several issues are related and which to close is unclear, the relation itself is ambiguous, completion cannot be judged, close authorization is absent, or the full auto-close target set cannot be determined and reconciled. Report the situation instead.

## Idempotency and partial failure

Merges are not run concurrently, so no parallel lock is used. For reruns and communication failures, check the pull request and issue state and existing comments before acting, and confirm the result after each write. If the merge succeeded but part of the follow-up failed, report the merge success and the unfinished follow-up separately. On rerun, do not repeat completed steps; retry only the failed ones after re-checking current state.
