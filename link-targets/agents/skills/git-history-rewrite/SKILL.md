---
name: git-history-rewrite
description: >
  Rewrite commit history (reorder, squash, split, drop, fix past commits, rebase onto a new base (ベース付け替え)) non-interactively without using `git rebase -i`.
  Defines worktree-free replay with `git merge-tree` and `git commit-tree`, history replay with cherry-pick, selection of the shortest method for each purpose,
  verification of rewrite results with `git range-diff`, and reflecting the result onto the original branch.
  Referenced for requests such as 「コミットをまとめたい」 (combine commits), 「順番を入れ替えたい」 (reorder), 「途中のコミットを直したい」 (fix intermediate commits), 「rebase したい」
  and 「履歴を整理したい」 (clean up history), and for conflict handling during a rebase.
---

# Git History Rewrite (non-interactive)

`git rebase -i` is prohibited by the harness rules (it is a command that opens an interactive editor).
**Do not use the workaround of mechanically rewriting the todo through `GIT_SEQUENCE_EDITOR` / `sequence.editor`**
(it goes against the intent of the rule, and a mistake in rewriting the todo silently destroys history).
Use suitable non-interactive commands or history replay with cherry-pick instead.

## Overview of the procedure

0. Prior confirmation → 1. Select method → 2. Execution → 3. Verification → 4. Reflect to original branch → 5. Clean up

Do not skip verification (3). A rewrite accident cannot be noticed until you look at the difference.

## 0. Prior confirmation

Local authorization is governed by "Task-commit rewrite exception" in `link-targets/agents/AGENTS.md`. If the task commits were published, apply "Published artifact modification (provisional)" in the `external-operation-authorization` Skill. Verify every condition before each operation; the exception covers amend, `git reset --hard`, `git branch -f`, and reflection to the original branch. In a checkout published through links, it covers only worktree-free replay (step 2-1) whose result keeps the tree of `<orig>`, reflected with `git update-ref` (step 4). Otherwise retain explicit user approval.
Record the task-ledger SHAs, publication status and the applicable review and reachability checks with freshness evidence, status output, whether the checkout is published through links, tree equality for worktree-free replay, pre-rewrite SHA, and recovery procedure. Missing or doubtful evidence disables the exception; do not infer ownership from author identity.
The exception does not authorize a role forbidden to write Git or external operations. The push and `--force-with-lease` rules below remain independent.

For the additional exception in condition 3 for Lifecycle-owned autosquash (called the clean-state exception below and applicable in any checkout), verify before the first status, including for policy provenance, in each repository where status will run, that every external program or side effect Git can trigger is either prevented or verified to leave the working tree, index, and submodule working trees untouched. Check clean, smudge, and process filters (including through `merge-tree` with `merge.renormalize`), textconv, external diff, fsmonitor, merge drivers, hooks, and automatic index updates. If any cannot be verified or prevented, do not use the exception.
Use `git -c core.fsmonitor=false --no-optional-locks status ...` for every status under that exception, including the clean-policy-path check. For provenance, compare only Git objects (`git show <verified-sha>:<path>`, `git rev-parse <verified-sha>:<path>`) and hashes of the loaded policy bytes (`git hash-object --no-filters <path>` or an OS hash), after verifying the graft and replacement preconditions in step 2-1. Never use a working-tree `git diff` for this comparison.

```bash
git -c core.fsmonitor=false --no-optional-locks status --porcelain --untracked-files=all --ignore-submodules=none
git rev-parse --abbrev-ref HEAD
git rev-parse HEAD
git log --no-show-signature --oneline --no-decorate <base>..HEAD
```

- If status is nonempty and the clean-state exception is unavailable, stop and ask the user to commit or stash. For eligible autosquash, resolve `MERGE_HEAD`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `rebase-merge`, `rebase-apply`, `sequencer`, and `BISECT_LOG` with `git rev-parse --git-path` and verify each is absent and `git ls-files -u` is empty. Stop if concurrent writes are suspected. After the safety checks above, record the successful status output as the baseline for step 4.
- For worktree-free replay (step 2-1), run the status check with `--ignore-submodules=dirty` instead, as explained there. Every other method keeps `--ignore-submodules=none`, because it can update submodule working trees, for example with `submodule.recurse=true`.
- Always record the output of `git rev-parse HEAD` (the SHA of the original tip); it is referred to as `<orig>` below.
  Do not rely on the reflog alone (recovery is troublesome if it is lost during the procedure).
- `<base>` is the starting point of the rewrite. If you do not know it, do not guess: suggest candidates using
  `git merge-base HEAD origin/main` or similar and ask the user.
- Check whether the original branch has been pushed (`git rev-parse --abbrev-ref '@{upstream}'`).
  Record and report a planned force push and verify its authority before execution. Reporting is informational for a push within standing authorization. Outside that authorization, require an explicit user instruction.

## 1. Choice of means

Cherry-pick replay is versatile but takes a lot of work and checks out other commits. If your purpose fits in one of the earlier rows of the table below, use that. In a checkout published through links, the exception covers only worktree-free replay (step 2-1) whose result keeps the tree of `<orig>`; every other row there needs explicit instruction, because `git commit` runs hooks that may change files and `git reset --soft` changes the tree of `HEAD` before the new commit exists.

| What I want to do | Means |
|---|---|
| Fold fixups into their targets in a linear range | worktree-free replay (step 2-1). Only this purpose qualifies for the clean-state exception, when it is "Lifecycle-owned autosquash" of unpublished task commits under `execution-lifecycle-gate` |
| Reorder, squash other commits, or change messages in a linear range | worktree-free replay (step 2-1) |
| Edit the last message or content | `git commit --amend` (pass the message as `-m`) |
| Combine the latest N items into one | `git reset --soft HEAD~N` + `git commit -m "..."` |
| Just replace the base (order and contents remain the same) | `git rebase --onto <new-base> <old-base> <branch>` |
| Split, change the content of, or drop earlier commits, or resolve conflicts | cherry-pick replay (step 2-2) |

`git rebase --onto` is non-interactive, so you can use it. Do not include `-i`.

## 2-1. Worktree-free replay

This replay creates the new commits as objects only. It never touches the working tree or the index; only the reflection in step 4 moves the branch ref. Run it in bash (Git Bash on Windows) so that message bytes are not re-encoded.

Use it only when all of the following hold; otherwise use another row of step 1.

- Before the first Git object read in step 0, verify that the graft file reported by `git rev-parse --git-path info/grafts` is absent, `git for-each-ref refs/replace/` prints nothing, and both `GIT_REPLACE_REF_BASE` and `GIT_NO_REPLACE_OBJECTS` are unset. If any precondition fails or cannot be verified, do not use this replay, because the checks may read different objects or parent links and replacement refs can change the tree Git sees at `HEAD`.
- `<base>` is a strict ancestor of `<orig>` (`git merge-base --is-ancestor <base> <orig>` succeeds and the two differ), and every commit in `<base>..<orig>` has exactly one parent (`git rev-list --min-parents=2 <base>..<orig>` prints nothing), so no root or merge commit is replayed.
- No commit in the range has an `encoding` header (`git log --no-show-signature --format=%e <base>..<orig>` prints only empty lines), because `git commit-tree` would not carry it over.
- No custom merge driver is configured (`git config --get-regexp '^merge\..*\.driver$'` prints nothing), because `git merge-tree` would run it.
- No `reference-transaction` hook is configured (`git hook list reference-transaction` reports none), because `git update-ref` would run it. Where `git hook list` is unavailable, check both `core.hooksPath` and `git rev-parse --git-path hooks`.
- Every configured clean or process filter (`git config --get-regexp '^filter\.'`) is known not to write outside the Git directory, such as Git LFS, because status checks may run it. Under the clean-state exception, verify before the first status in each repository that any filter which may run writes neither outside the Git directory nor to the working tree or index. Without the clean-state exception, do the filter check before the first status in a checkout published through links. With `--ignore-submodules=dirty`, status skips submodule working-tree changes but still shows moved submodule commits. Equal trees keep all recorded submodule commits unchanged.
- `i18n.commitEncoding` is unset or UTF-8, so that `git commit-tree` adds no `encoding` header. Step 3 confirms that the new commits have none.

Judge each check by its exit status as well as its output. `git config --get-regexp` and `git hook list` exit with 1 when nothing is found, which is the expected result here; any other nonzero status is an error, so stop.

```bash
# Apply the original commit <c> on top of the new tip <tip>. The first output line is the resulting tree.
git merge-tree --write-tree --merge-base=<c>^ <tip> <c>
# Copy the original message bytes and author, then record a commit with that tree.
# Run cat-file on its own so that its exit status is not hidden by a pipeline.
git cat-file commit <c> > <raw file>
sed '1,/^$/d' <raw file> > <message file>
GIT_AUTHOR_NAME="$(git show --no-show-signature -s --format=%an <c>)" GIT_AUTHOR_EMAIL="$(git show --no-show-signature -s --format=%ae <c>)" \
  GIT_AUTHOR_DATE="$(git show --no-show-signature -s --format=%ad --date=raw <c>)" \
  git commit-tree <tree> -p <tip> -F <message file>
```

- Keep the raw and message files under the OS temporary directory.
- Judge `git merge-tree` by its own exit status, not through a pipeline: 0 means a clean result, and any other status means stop (1 is a conflict; others are errors such as a bad argument or a missing object). Resolving a conflict needs cherry-pick replay (step 2-2), which in a checkout published through links needs explicit instruction.
- **Reorder**: apply the commits in the new order, each on top of the previous result.
- **squash or fixup**: apply each commit of the group in turn, recording each intermediate result with `git commit-tree` so that it can serve as the next `<tip>`. Then record one commit from the last tree with the group's parent: `git commit-tree <last tree> -p <group parent> -F <message file>`, keeping the author and message of the group's first commit unless the new message says otherwise. The intermediate commits stay unreferenced.
- **Message change**: pass a new message file for that commit.
- **Combine every commit after `<base>`**: `git commit-tree "<orig>^{tree}" -p <base> -F <message file>`.
- `git commit-tree` runs no hooks, including `commit-msg`. Write any new message under the `commit-message` Skill. A reordered intermediate commit can hold a tree that no hook or check has seen; only the final tree is checked, and when it equals the tree of `<orig>`, the branch as a whole gains no unchecked content.
- The last commit created is `<new>`. Steps 3 and 4 use it in place of `HEAD`. In step 3, also confirm that `git rev-list --min-parents=2 <base>..<new>` prints nothing, that `git rev-list --count <base>..<new>` matches the intended number of commits, that `git log --no-show-signature --format=%e <base>..<new>` prints only empty lines, and that each replayed commit whose message was not meant to change has the same message bytes and author name, email, and date as its original.

## 2-2. cherry-pick replay

```bash
# Create a temporary branch from the base (use -c, not -C)
git switch -c rewrite/<original branch name> <base>

# Stack them in the desired order
git cherry-pick <sha-a>
git cherry-pick <sha-b> <sha-c>
```

- **Use `-c` instead of `-C`.** `-C` forcibly recreates a branch of the same name, so the previous attempt
  would silently disappear. If the branch already exists and an error occurs, check its contents and ask the user how to handle it.
- The single command `switch -c <temp branch name> <base>` is enough; the two-step approach of "`switch -C` then `reset --hard <base>`" is unnecessary.
  It creates a new branch with a name different from the original branch, so the original branch ref does not move
  and the original tip (`<orig>`) is not lost.

Type per operation:

- **drop**: Do not cherry-pick the SHA.
- **Sort**: Change the order of cherry-pick.
- **squash**: Stack the range to be combined in the index with `git cherry-pick -n <sha>...`, and finally run `git commit -m "..."`.
- **Message change**: `git cherry-pick <sha>` followed by `git commit --amend -m "..."`.
  `-e` / `--edit` opens the editor, so do not use it.
- **Content correction**: Edit the file immediately after cherry-picking the target, then `git add` + `git commit --amend --no-edit`.
- **Split**: Apply the commit without committing using `git cherry-pick -n <sha>`, unstage with `git reset HEAD`, then
  repeat `git add` + `git commit` for each chunk you need.

## Conflict handling

```bash
git status            # conflicting files and progress
# After resolving the file
git add <resolved file>
git -c core.editor=true cherry-pick --continue
```

- `cherry-pick --continue` does not open an editor unless the original cherry-pick was started with `-e` / `--edit` (confirmed with Git 2.55; it does not hang even with `core.editor=vim`). The `git -c core.editor=true` prefix above is insurance in case `-e` was attached accidentally and exists only to prevent a hang. This editor override is different from mechanically rewriting the todo; it is harmless, so keep it.
- Do not use `git cherry-pick --skip` unless the user has explicitly approved dropping that identified commit, either in the existing rewrite scope or by a subsequent instruction. A conflict or empty pick does not itself establish that approval.
- Do not try to resolve a conflict when you cannot tell how to resolve it. Report it to the user and ask for instructions;
  `git cherry-pick --abort` returns the temporary branch to its previous state (the original branch is untouched).
- If `git config --get rerere.enabled` is `true`, a recorded conflict resolution is applied automatically when the same conflict is met again. If a replay is likely, enabling it in advance makes rework easier. Change repository-local or global `rerere` configuration only when the approved configuration scope explicitly covers the setting, repository, and local or global destination. Reuse approval already covering that change; otherwise obtain approval before changing configuration.
- You can check the remaining picks at `.git/sequencer/todo`.

## 3. Verification (required)

Perform two checks with different roles. Only the former can be used to decide pass/fail mechanically; the latter is for visual inspection. After worktree-free replay, read `HEAD` below as `<new>`.

### 3-1. Tree matching (pass/fail gate)

If you only want to sort, squash, or change the message, but the final content should remain the same:

```bash
git diff <orig> HEAD   # the output should be empty
```

After worktree-free replay, compare the tree IDs instead: `git rev-parse "<orig>^{tree}"` and `git rev-parse "<new>^{tree}"` must be equal. In a checkout published through links, run any `git diff` or `git range-diff` with `--no-ext-diff --no-textconv`. Under the clean-state exception in any checkout, use those flags for all comparisons between Git objects, including the `range-diff` below.

If the trees differ or the diff is not empty, either a cherry-pick was missed or a conflict was resolved wrongly. Identify the cause and redo the work instead of moving on to the reflection.

If the rewrite includes an intended drop or content change, the output will not be empty; confirm that it consists **only** of the intended changes.

### 3-2. Review by commit

```bash
git -c log.showSignature=false range-diff --no-ext-diff --no-textconv <base>..<orig> <base>..HEAD
```

Check the commit correspondence with the symbols `=` (unchanged) / `!` (changed) / `<` `>` (present on one side only): whether
commits that were supposed to be dropped have disappeared, whether unintended message changes have crept in, and whether a split
has the intended granularity.

- **It is not abnormal in itself for `range-diff` to show differences in commit contents.** Reordering commits that touch the same area changes individual patches even when the final trees match exactly. Do not use the presence or absence of differences as a pass/fail judgment; the actual pass/fail criteria are in 3-1.

Report the verification results to the user together with the lists of commits before and after the rewrite.

## 4. Reflection to the original branch

For the temporary-branch replay workflow, reflecting the verified result to the original branch requires explicit user approval or freshly verified evidence satisfying every condition of the exception in step 0. Until either is established, keep the original branch at `<orig>` and retain the temporary rewrite branch. If reflection is declined, retain both branches and report their names and tip SHAs. Do not move or delete either branch without authorization covering that operation.

```bash
git branch -f <original branch> HEAD
git switch <original branch>
```

For worktree-free replay, the original branch is still checked out. Reflect only after step 3 passes, under the same authorization, and only when all of the following hold immediately before the update:

- `git rev-parse "<new>^{tree}"` equals `git rev-parse "<orig>^{tree}"`.
- `git symbolic-ref HEAD` prints `refs/heads/<original branch>`.
- Status succeeds and is empty when clean status is required. For eligible autosquash, recheck for in-progress operations and unmerged entries, and compare status with the step 0 baseline immediately before updating the ref. On a mismatch, stop before moving the ref.
- No other process is writing to this checkout or its index; if one may be, stop.

```bash
git -c core.fsmonitor=false --no-optional-locks status --porcelain --untracked-files=all --ignore-submodules=dirty
git update-ref -m "rewrite: <reason>" refs/heads/<original branch> <new> <orig>
git -c core.fsmonitor=false --no-optional-locks status --porcelain --untracked-files=all --ignore-submodules=dirty
```

The old value `<orig>` makes `git update-ref` fail if the branch has moved since `<orig>` was recorded. Immediately after the update, require successful status and recheck it against the same expectation. If status fails or differs, stop further operations, verify the actual ref and state, and report them. Matching status is a supplementary check because content can change while the same `M` or `??` remains.
To undo the reflection, repeat the step 0 safety checks and the same pre- and post-update checks with `<new>` and `<orig>` swapped and use `git update-ref -m "rewrite: undo" refs/heads/<original branch> <orig> <new>`.

If the trees differ, `git update-ref` would leave the working tree and index behind the branch. Do not use it; outside a checkout published through links, reflect with `git reset --hard <new>` under that authorization, and in a checkout published through links, obtain explicit instruction first.

Apply "Push special rule" in the `external-operation-authorization` Skill immediately before publishing rewritten history. Outside standing authorization, require explicit instructions naming `--force-with-lease` and the target ref and covering the repository, remote, sending ref, actual range, and execution conditions. Never use plain `--force`.

```bash
git push --force-with-lease=refs/heads/<dst>:<sha> <remote> <src>:refs/heads/<dst>
```

## 5. Clean up

```bash
git branch -d rewrite/<original branch name>
```

- Worktree-free replay creates no temporary branch, so there is nothing to delete.
- After approved reflection of the temporary-branch replay, the original branch points to the verified rewritten tip. Delete the temporary branch only within the authorized cleanup scope, using `-d`, never `-D`. If deletion fails, retain the branch and report the reason.
- Keep the original branch and the recorded `<orig>` SHA available until the user confirms the results. Recording `<orig>` does not create a backup ref or guarantee retention of the original history.

## What not to do

- Use of `git rebase -i` and mechanical rewriting of todo with `GIT_SEQUENCE_EDITOR` / `sequence.editor`.
- Skip verification (step 3) and reflect/push.
- Run `git branch -f` or `git reset --hard` without explicit user approval or verified eligibility under the step 0 exception.
- Move the checked-out branch with `git update-ref` to a commit whose tree differs from that of `<orig>`.
- Push outside the applicable authorization, or use plain `--force`.
- Do not use `git cherry-pick --skip` unless the user has explicitly approved dropping that identified commit, either in the existing rewrite scope or by a subsequent instruction. A conflict or empty pick does not itself establish that approval.
- Start rewriting with nonempty status unless the clean-state exception in step 0 applies.

<!-- reference-kind: policy-precedence; target: link-targets/agents/AGENTS.md -->
