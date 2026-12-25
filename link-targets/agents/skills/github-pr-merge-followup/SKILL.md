---
name: github-pr-merge-followup
description: Use when the user asks an agent to merge a GitHub pull request in a repository that has adopted this workflow, so the related issue is updated and closed as part of the same merge task. Covers the required Issue mapping section in the pull request body, pre-merge checks, confirming the merge actually landed, and idempotent post-merge issue follow-up. It does not authorize merging by itself; merge authorization follows the existing rules. Not for reviewing pull requests or for merges the user performs themselves.
metadata:
  short-description: Merge a PR and follow up its related issue
---

# GitHub PR merge follow-up

When a repository has adopted this workflow and the user asks an agent to merge a pull request there, treat the related issue's update and closure as part of the same task instead of waiting for a separate instruction. GitHub service operations follow the `github` Skill; authorization boundaries and write outcomes follow `external-operation-authorization`, and comment content follows `external-posting` when those responsibilities arise.

This skill grants no merge authorization. Whether a merge may happen at all, and under what conditions, follows the existing authorization rules and the user's instruction for the task. It only fixes how an authorized merge is checked beforehand and followed up afterwards.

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
- `Relation` is `implements`, `partial`, or `related`. Automatic follow-up targets the `implements` issue, in principle exactly one. `partial`, `related`, and other-repository rows are reference information and are never auto-closed.
- `Completion` states how much of the issue this pull request completes: `complete` for the whole issue, `partial` otherwise. It is the author's claim, not proof; the completion judgment below still applies.
- A pull request without an Issue mapping is not merged by an agent under this workflow; report that instead of guessing the related issue.
- `Fixes` / `Closes` and similar keywords are GitHub auto-close triggers, not proof of completion. Their presence never replaces the completion judgment below.

## Before merging

- Fix the target pull request and repository uniquely, and identify the related issue from the Issue mapping.
- Read the issue body, its checklist items, and its completion conditions.
- Check the pull request body and commit messages for close triggers (`Fixes`, `Closes`, and equivalents). If a trigger would auto-close an issue whose overall completion cannot be confirmed, do not start the merge; report and stop. An unintended auto-close is the one ambiguity that blocks the merge itself.
- Ordinary ambiguity does not block the merge: leave the affected checklist items incomplete and report them. A case that needs strict verification is not merged by an agent under this workflow at all.
- Confirm the current state of the pull request, the issue, and existing follow-up comments, so a rerun can tell what is already done.

## Confirming the merge landed

Merge completion means the pull request actually reached `MERGED` into its base branch, with `mergedAt` or the merge commit confirmed. Enqueueing in a merge queue, enabling auto-merge, and waiting in a queue are not completion. Do not start follow-up until completion is confirmed, then re-read the issue so GitHub's auto-close and any other updates are reflected before acting.

## After merging

- Update checklist items that the merged change demonstrably implements, and update the issue body where it now differs from what was merged.
- Post one comment summarizing what was done, with a link to the merged pull request. Include the fixed marker `<!-- github-pr-merge-followup: owner/repo#PR -->` with the actual repository and pull request number; if a comment with the same marker already exists, do not post another.
- Close the issue when it is still open and overall completion is confirmed. If GitHub already auto-closed it, do not repeat the operation. A trigger is not required: confirmed completion is enough for this skill to close it.
- Being auto-closed is not itself evidence of completion. If the content is actually incomplete, report that and do not reopen automatically.

## Judging checklist items

Infer each item's correspondence from the issue body, pull request body, diff, and test results.

- Update items that naturally correspond to the merged change.
- Leave partially done, contradicted, or undecidable items unchanged and report them.
- Inference alone is not the basis for overall completion; if the completion conditions cannot be judged, do not close.

Do not auto-close when any of these holds: incomplete checklist items remain, the pull request covers only part of the issue, several issues are related and which to close is unclear, the relation itself is ambiguous, completion cannot be judged, or a close trigger exists but overall completion cannot be confirmed. Report the situation instead.

## Idempotency and partial failure

Merges are not run concurrently, so no parallel lock is used. For reruns and communication failures, check the pull request and issue state and existing comments before acting, and confirm the result after each write. If the merge succeeded but part of the follow-up failed, report the merge success and the unfinished follow-up separately. On rerun, do not repeat completed steps; retry only the failed ones after re-checking current state.
