# Local reference clone for agent instructions

For autonomous agents with their own persistent machine (local Codex, Claude
Code, Muse, Dot cloud). Web-only agents use their existing reference procedure.
This runbook is not an activation rule and does not replace the current
[common instructions](../autonomous-agents/custom-instructions.md) or a direct
instruction to retrieve the canonical URL.

A dedicated clone following `master` makes freshness and changed files
checkable and may reduce repeated retrieval/input. Automatic reload, continuous
freshness and token savings are unproven. [Issue #491](https://github.com/the9ball/.dotfiles/issues/491)
owns the separate routing and reread policy decision.

## Set up a separate reference clone

Choose a new directory, separate from task and other agents' checkouts.
"Read-only" means no task edits, commits or pushes, not an ACL: refresh writes
Git metadata and the working tree. On POSIX, with exclusive path control:

```sh
set -eu
ref="$HOME/dotfiles-reference"
test ! -e "$ref" && test ! -L "$ref" || exit 1
git clone --single-branch --branch master \
    https://github.com/the9ball/.dotfiles.git "$ref"
```

On Windows choose an analogous absent directory. Use public HTTPS without
credentials or global Git, shell or host changes. Never replace an existing
path; inspect a reference clone as below. Stop if ownership/absence is unclear.

## Refresh before using the clone

At related work start, on update notifications and before linking, verify and
refresh. This POSIX example assumes a known, exclusively controlled reference
directory; use equivalent Windows checks. Stop on failure or unexpected results.

```sh
set -eu
ref="$HOME/dotfiles-reference"
url=https://github.com/the9ball/.dotfiles.git
test -d "$ref"
test ! -L "$ref"
physical_ref=$(cd "$ref" && pwd -P)
worktree=$(git -C "$ref" rev-parse --show-toplevel)
physical_worktree=$(cd "$worktree" && pwd -P)
test "$physical_ref" = "$physical_worktree"
origin=$(git -C "$ref" remote get-url --all origin)
branch=$(git -C "$ref" symbolic-ref HEAD)
upstream=$(git -C "$ref" rev-parse --symbolic-full-name '@{upstream}')
test "$origin" = "$url"
test "$branch" = refs/heads/master
test "$upstream" = refs/remotes/origin/master
status=$(git -C "$ref" status --porcelain --untracked-files=all)
test -z "$status"
old=$(git -C "$ref" rev-parse HEAD)
git -C "$ref" pull --ff-only --no-tags origin master
new=$(git -C "$ref" rev-parse HEAD)
tracked=$(git -C "$ref" rev-parse refs/remotes/origin/master)
test "$new" = "$tracked"
remote=$(git -C "$ref" ls-remote --symref origin HEAD refs/heads/master)
test "$remote" = "$(printf 'ref: refs/heads/master\tHEAD\n%s\tHEAD\n%s\trefs/heads/master' "$new" "$new")"
status=$(git -C "$ref" status --porcelain --untracked-files=all)
test -z "$status"
printf '%s -> %s\n' "$old" "$new"
git -C "$ref" log --oneline "$old..$new"
git -C "$ref" diff --name-status "$old" "$new"
```

Require the actual Git worktree root to equal the physical reference directory.
On Windows compare resolved paths equivalently and reject a linked/reparse
reference directory; a broken clone must not fall through to its parent repo.

Fast-forward alone does not prove freshness: require HEAD, origin/master and
fresh remote master to agree; record the SHAs and check time. Wrong branch or
origin, dirty/divergent clone, or remote advance during the check means stop
and re-establish the intended source. No reset, clean, force-update or discard.
Freshness holds at the check, not indefinitely.

On update inspect `git diff "$old" "$new"` and affected dependencies. Reread
complete applicable rules where required by direct instructions, policy or
uncertainty. A matching SHA does not waive required reads or prove activation.

## Publish the link

See [link-targets/README.md](../link-targets/README.md) for the mapping.
Link `~/.agents` to the reference clone's `link-targets/agents` directory itself.
After refresh and with exclusive control, create only an absent link, retaining
a correct existing link. Never edit through published links.

```sh
set -eu
ref="$HOME/dotfiles-reference"
target="$ref/link-targets/agents"
link="$HOME/.agents"
test -d "$target"
test -f "$target/AGENTS.md"
test -f "$target/guides/README.md"
expected=$(cd "$target" && pwd -P)
if [ -L "$link" ]; then
    actual=$(cd "$link" && pwd -P)
    test "$actual" = "$expected"
elif [ -e "$link" ]; then
    printf '%s\n' 'Existing non-link path; stop.' >&2
    exit 1
else
    ln -s "$target" "$link"
fi
test -L "$link"
actual=$(cd "$link" && pwd -P)
test "$actual" = "$expected"
cmp "$link/AGENTS.md" "$target/AGENTS.md"
cmp "$link/guides/README.md" "$target/guides/README.md"
```

Stop on broken/mismatched links, path change or unclear ownership without
removing existing paths. Verify resolved sentinels stay inside the canonical
instruction directory; use the existing strict reference path rules.

On Windows, inspect the path including reparse points. If present, require a
directory Junction (`LinkType=Junction`) with the correct resolved target.
Stop on broken links, ordinary paths or wrong targets. Only after confirming
absence and exclusive ownership, use PowerShell
`New-Item -ItemType Junction -Path <link> -Target <target>` without `-Force`.
Verify the real target and compare both linked sentinels with the canonical
copies. This manual Windows procedure has not been executed.

The chezmoi [POSIX symlink template](../chezmoi/.chezmoiscripts/run_after_junctions.sh.tmpl)
and [Windows Junction template](../chezmoi/.chezmoiscripts/run_after_junctions.ps1.tmpl)
manage six links from the chezmoi source directory and reject unexpected
existing paths. Use that route only if the source, all targets and effects are
in scope. Do not run a blanket `chezmoi apply` just to link instructions:
it can also change shell, Git and host settings. Manual linking does not
configure automatic loading.

## Recovery and evidence

Unusable clone/link: do not replace it automatically. Fall back to the current
canonical [raw master instructions](https://raw.githubusercontent.com/the9ball/.dotfiles/master/autonomous-agents/custom-instructions.md)
and required sources under existing retrieval rules. Stop dependent work if
current remote revision/content cannot be verified; no stale/truncated rules.

Recorded cases:
- Muse reported a master-following reference clone at
  `~/workspace/dotfiles-muse`, a manual `~/.agents` link, ff-only update and
  HEAD comparison, without chezmoi apply
  ([Issue #491 record](https://github.com/the9ball/.dotfiles/issues/491#issuecomment-8090529124)).
- Dot's Linux cloud used `~/dotfiles-reference` and an absent `~/.agents`
  symlink to its `link-targets/agents`. Master advanced during setup: the
  guarded ff-only refresh advanced from `50808391698fa8361a4fa2918493ea05904e1c0e`
  to `e83dcb0bb9e21be061703cc773a98821e715fd59`. HEAD, origin/master and
  fresh remote master matched; the clone was clean. A repeated pull was
  already up to date, retained the link and byte-for-byte matching AGENTS.md
  and guides/README.md; the external-operation-authorization Skill was
  readable. A disabled clone-local push URL was a guardrail, not an ACL;
  no global config or chezmoi apply was used.

Dot did not verify Windows/macOS, other links, full apply, reload or token savings.
