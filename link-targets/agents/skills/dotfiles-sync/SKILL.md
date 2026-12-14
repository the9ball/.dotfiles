---
name: dotfiles-sync
description: Bring the local `~/.dotfiles` checkout and environment up to date - check the working tree, fast-forward `master` to `origin/master`, run the shared Renovate workflow on demand for aqua and winget and wait for any resulting update pull request to merge, then review `chezmoi diff` and apply it with the user's approval, and on Windows install missing `winget.json` packages and bring older installed packages up to their pinned versions. Use for requests such as `dotfilesを最新にして` (bring dotfiles up to date), `aquaを今すぐ更新して同期して` (update aqua now and sync), or `masterを取り込んでchezmoi applyまで` (pull master and run chezmoi apply). Not for editing `aqua.yaml` or `winget.json` by hand, changing the workflow, other repositories, or upgrading to the latest winget versions (use `winget-upgrade`).
---

# dotfiles sync

The `renovate.yaml` workflow updates aqua and winget dependencies and enables GitHub auto-merge, which waits for `ci-required` to pass. Do not run `aqua update` locally, and do not commit, push, or open a pull request in this skill.

The commands are written for a POSIX shell, except the Windows probes in step 6 and step 7, which use PowerShell 7 (`pwsh`). In PowerShell, quote arguments that contain `@{`, `{`, or `$`.

## 0. Fix the target and the scope

- **Checkout:** `git rev-parse --show-toplevel` is the `~/.dotfiles` directory, and `git remote get-url origin` is one of `https://github.com/the9ball/.dotfiles(.git)` or `git@github.com:the9ball/.dotfiles(.git)`. Otherwise stop.
- **GitHub:** pass `-R github.com/the9ball/.dotfiles` to every `gh` repository command in this skill (written as `-R "$REPO"` below after `REPO=github.com/the9ball/.dotfiles`), and `--hostname github.com` to `gh api`, which has no `-R`. Then neither `GH_REPO`, `GH_HOST`, nor the remote configuration can select another repository or host.
- **Package update:** the workflow updates aqua and winget together. Include steps 3 and 4 when the user explicitly requests that shared update. If the request only names aqua (for example `aquaを今すぐ更新して同期して`) or asks to sync generally, explain the shared scope and confirm whether to include the workflow before step 3. Skip steps 3 to 5 when the shared update is excluded. A sync includes updating older installed winget packages to the versions pinned in the synced checkout in step 7. A merged update PR can therefore update winget packages on the host.

## 1. Check the working tree

```sh
git status --porcelain=v1 --untracked-files=all
git status
```

Stop and report when HEAD is detached or a merge, rebase, cherry-pick, or revert is in progress (the second command shows these). Record the starting branch for the report; do not switch back to it automatically.

When the first command prints anything, show the user a short summary per file (the kind of change, and whether it touches `aqua.yaml`, `aqua-registry.yaml`, `winget.json`, `.pre-commit-config.yaml`, or `chezmoi/`). When `winget.json` has uncommitted changes, take `git hash-object --no-filters -- winget.json` together with the summary and include the blob ID in it. Then ask which of these to do:

- **Stop** so the user can deal with it.
- **Continue as is.** Offer this only when the changes do not block `git switch master` and the fast-forward. Warn that `chezmoi apply` reads the working tree (`sourceDir` is under `~/.dotfiles`), so uncommitted changes under `chezmoi/` and in the manifests above are applied as well. On Windows, also warn that step 7 uses any uncommitted `winget.json` you presented for both import and pinned upgrades, and record its blob ID. When the package update is included, also warn that an uncommitted `aqua.yaml` change will make the fast-forward in step 5 fail once the update PR is merged.
- **Something else** the user specifies.

Never stash, discard, commit, or delete anything on your own.

## 2. Fast-forward master

Run the commands of each block in order, and stop and report when one fails; do not run the commands after it. The blocks chain dependent commands with `&&` for that reason.

```sh
git fetch --prune origin &&
  git rev-parse --verify 'refs/remotes/origin/master^{commit}'
```

Record the printed OID as the **sync target**, and use it below in place of `<sync-target>`; shell variables do not carry over between commands.

```sh
git log --oneline <sync-target>..refs/heads/master
```

When the current branch is not `master` and has an upstream, also check `git log --oneline '@{u}..HEAD'`. Report local commits that are not on the remote. Commits on `master` itself must be resolved by the user before continuing, because the fast-forward would keep them and `chezmoi apply` would apply them.

```sh
git switch master &&
  git merge --ff-only <sync-target> &&
  git symbolic-ref --short HEAD &&
  git rev-parse HEAD
```

If the fast-forward fails, stop and report the local and remote commits that differ. Do not reset, rebase, or merge.

When the current branch is `master` and `HEAD` equals the sync target, record the sync target as the **synced commit**. Otherwise other work moved the checkout; stop and report. Step 5 replaces the synced commit when it runs.

## 3. Start the package update

Apply `external-operation-authorization` to dispatching the workflow. Step 0 authorizes **one** dispatch of `renovate.yaml` on `master` in `github.com/the9ball/.dotfiles` to update aqua and winget dependencies in a shared PR, including auto-merge of the resulting PR after required checks pass. Another dispatch requires a new user instruction. If App permissions are insufficient, stop and ask the user before changing permissions or repository settings.

Check for work already in flight. Use the same PR filter throughout, with the login matching the created App's slug.

```sh
RENOVATE_PR_FILTER='map(select(.author.login == "app/the9ball-dotfiles-renovate" and (.headRefName | startswith("renovate/"))))'
gh pr list -R "$REPO" --state open --limit 200 --json number,url,headRefName,author
(
  for status in queued in_progress requested waiting pending; do
    gh run list -R "$REPO" --workflow renovate.yaml --status "$status" --limit 1 \
      --json databaseId,status,createdAt || exit "$?"
  done
)
```

Count the PRs before applying `RENOVATE_PR_FILTER` to the JSON with jq. If the list reached the limit, double it and repeat until the response has fewer entries than the limit. Stop and report if any lookup fails, the PR list is incomplete, or multiple Renovate PRs are open. Otherwise:

- A queued or running update run: skip the dispatch and go to step 4.1 with the newest such run. Record its ID and `createdAt` as the **anchor run**.
- Only an open Renovate PR: skip the dispatch and go to step 4.3 with that PR number.
- Neither: dispatch once:

```sh
gh workflow run renovate.yaml -R "$REPO" --ref master
```

This requires the aqua-managed GitHub CLI (`cli/cli` v2.106.0 in `aqua.yaml`), which requests `return_run_details` and prints the run URL when GitHub returns it. Take the run ID from the dispatch response URL and read its `createdAt` to record the anchor run. If no run URL is printed, stop and report that the outcome could not be confirmed. A dispatch may already have been accepted.

## 4. Wait for the update

Run each wait in the background, because it can outlast the tool timeout, and keep the whole of step 4 under about 30 minutes. When that is exceeded, report the state and let the user decide.

### 4.1 The update workflow

```sh
gh run watch <run-id> -R "$REPO" --exit-status --interval 30 --compact
```

A nonzero exit covers both failure and cancellation, so read `gh run view <run-id> -R "$REPO" --json status,conclusion` afterwards and branch on it. When `status` is not `completed` (the watch itself ended early, for example on a network error), watch the same run again within the time limit. Otherwise branch on `conclusion`:

- `success`: go to step 4.2.
- `cancelled`: the workflow's `concurrency` group may have replaced it with a newer pending run. Do not dispatch again. Run the in-flight checks of step 3 once more. If a newer run is active, record it as the anchor and go to step 4.1. Otherwise list `renovate.yaml` runs with `--json databaseId,createdAt,status,conclusion` and take the most recent completed, non-cancelled run created after the anchor run's `createdAt`. If its conclusion is `success`, make it the anchor and go to step 4.2. For any other conclusion, handle that run with its own ID as in the next item. If the lookup succeeds and there is no replacement run, go to step 4.3 with the open Renovate PR, or stop and report if there is none.
- Any other conclusion (such as `failure`): show the failing steps with `gh run view <run-id> -R "$REPO" --log-failed` (filtered excerpts). Use the open-PR query in step 3 and report any open Renovate PR alongside the failure, then stop.

### 4.2 Determine the outcome of a successful run

Read the anchor run's `startedAt` and query matching PRs in one list so that a merge during the lookup can appear as either state.

```sh
gh run view <run-id> -R "$REPO" --json startedAt
gh pr list -R "$REPO" --state all --limit 200 \
  --json number,url,headRefName,author,state,mergedAt,mergeCommit
```

Repeat the PR lookup at a larger limit if it reached the limit, as in step 3, then apply `RENOVATE_PR_FILTER`. Count an `OPEN` PR or a `MERGED` PR with `mergedAt` at or after the anchor run's `startedAt`. Stop and report if either lookup fails, the PR list is incomplete, the start time is missing, multiple PRs qualify, or the evidence conflicts.

- **One open PR:** report PR creation and go to step 4.3 with its number.
- **One qualifying merged PR:** go to step 4.4 with its number.
- **Neither:** report "no updates" and go to step 5.

### 4.3 Wait for the checks

First read `gh pr view <number> -R "$REPO" --json state,headRefName,headRefOid,autoMergeRequest`:

- `MERGED`: it was merged in the meantime. Go to step 4.4.
- `CLOSED`: stop and report.
- `OPEN`: stop and report if `autoMergeRequest` is null. Renovate 44.263.5 only logs a failure to enable auto-merge, so the update run can still succeed. Read the PR's CI runs with `gh run list -R "$REPO" --workflow ci.yaml --event pull_request --branch <headRefName> --json headSha,status,conclusion` and keep those for `headRefOid`. Stop and report the PR if the newest run for `headRefOid` has `conclusion` set to `action_required`. Ask the user before changing permissions or settings. For a PR found in the in-flight lookup, also stop if there is no CI run for that commit.

```sh
gh pr checks <number> -R "$REPO" --watch --required --fail-fast --interval 30
```

The required check (`ci-required`, set by a repository ruleset) is created only after the jobs it depends on. When the command exits because no checks or no required checks are reported yet, treat it as pending and run it again after about 30 seconds, within the overall time limit. While the watch runs, recheck the CI run for the current PR head. If it reports `action_required`, stop the watch and report the approval requirement. When a check fails or is cancelled, stop and report the PR URL and the failing checks. The PR stays open and is not merged.

### 4.4 Confirm the merge

Auto-merge runs shortly after the required checks pass. Read `gh pr view <number> -R "$REPO" --json state,mergedAt,mergeCommit,mergeStateStatus,autoMergeRequest` up to about ten times at 15-second intervals.

- `MERGED`: keep `mergeCommit.oid` and continue.
- `CLOSED` without merging, or still `OPEN`: stop and report `mergeStateStatus` and `autoMergeRequest`, which show whether auto-merge is still enabled and what it waits for.

## 5. Fast-forward master again

Run after every outcome of step 4 that did not stop, including "no updates", because a scheduled update may have been merged while the workflow ran. Repeat the commands of step 2, including recording the synced commit. When a PR was merged, also confirm that `master` contains its merge commit:

```sh
git merge-base --is-ancestor <merge-commit-oid> HEAD
```

## 6. Review and apply chezmoi changes

First confirm which source and destination chezmoi uses:

```sh
chezmoi source-path
chezmoi execute-template '{{ .chezmoi.workingTree }} {{ .chezmoi.destDir }}'
```

The source path must be the `chezmoi` directory of this checkout (the repository sets it through `.chezmoiroot`), the working tree must be this checkout, and the destination must be the user's home directory. Otherwise stop.

```sh
chezmoi status --exclude=scripts
chezmoi diff --exclude=scripts
chezmoi status --include=scripts
```

Write long `chezmoi diff` output to a new file under the OS temporary directory and read filtered excerpts. Present to the user:

- the files that will be added, changed, or removed;
- **locally modified targets:** entries whose first status column is not a space were changed since chezmoi last wrote them, and `chezmoi apply` would ask interactively whether to overwrite them, which a non-interactive shell cannot answer. Show their `chezmoi diff`, and let the user choose between overwriting them with `chezmoi apply --force` (only with explicit approval of that overwrite) and stopping so that they resolve the targets themselves (for example with `chezmoi merge` or an interactive `chezmoi apply`). Do not apply only part of the targets;
- the scripts that will run, in two groups:
  - **Every apply:** plain `run_before_*` and `run_after_*` scripts, such as `00-aqua-policy`, `environment`, and `junctions`.
  - **Triggered by this change:** `run_onchange_*` and `run_once_*` scripts. Base the list on what `chezmoi status --include=scripts` actually reports, and show their rendered bodies from `chezmoi diff --no-pager --use-builtin-diff`. For reference, `tools` reruns when `aqua.yaml`, `aqua-registry.yaml`, or `.pre-commit-config.yaml` changes, and on Windows also when `winget.json` changes. It runs `aqua install`, and on Windows also imports the winget packages. Renovate's changes to `winget.json` can trigger `tools` on each apply after such an update. On Windows, a cloudflared version change also reruns `update-cloudflared-service`, which updates the `Cloudflared` service.

Scripts of the other OS can also be listed; chezmoi does not run a script whose template renders empty.

`chezmoi apply` changes files outside the repository and runs those scripts, so run it only after the user approves what you presented. When there is no file change and no triggered script, tell the user and skip the apply unless they ask for it.

On Windows, make these pre-launch checks before requesting apply approval. If either indicates that a prompt is possible, combine readiness confirmation with the apply approval under shared `AGENTS.md` "Interaction / Autonomy". Describe any prompts in the order they can occur during that apply. Repeat the checks whenever you present a changed state, and recreate the 7.1 copy if `winget.json` changes.

- Inspect the rendered bodies of scripts that will run for elevation requests such as `-Verb RunAs` or `Verb = 'runas'`. Count those requests unless the script's own pre-elevation check rules them out. For `run_once_after_enable-sudo`, use the following probe. A missing system binary or exit 0 rules out its elevation prompt.

```powershell
$enableSudoMayPrompt = $true
try {
  $sudoExecutable = Join-Path $env:SystemRoot 'System32\sudo.exe'
  if (Test-Path -LiteralPath $sudoExecutable -PathType Leaf -ErrorAction Stop) {
    # Use the script's read-only status query, independent of localized output.
    $global:LASTEXITCODE = $null
    & $sudoExecutable config *> $null
    $enableSudoMayPrompt = $LASTEXITCODE -ne 0
  } else { $enableSudoMayPrompt = $false }
} catch { $enableSudoMayPrompt = $true }
$enableSudoMayPrompt
```

- If `tools` will run, perform 7.1 now and use the 7.2 pre-import check with a fresh query ID. Missing packages, inconclusive checks, and an early 7.1 failure all make readiness necessary. A failed, `not-run`, or `pending` pre-check is inconclusive for apply. Continue to the combined approval and readiness request. The tools script warns and skips import if it cannot get the lock. Step 7 still has its own 7.1 and lock stop rules.

The approval covers only the state you presented, including the content of every script that will run. Take the fingerprint below before and after collecting the output you present, and present it only when the two match (otherwise collect it again). Immediately before the apply, take the fingerprint once more. If it differs from the presented one, do not apply: present the new state and ask for approval again. Judge failure by the exit status of the block, not by its output, which still prints a hash on failure; if it fails, do not apply either.

```sh
set -o pipefail
{
  git rev-parse HEAD &&
  git status --porcelain=v1 --untracked-files=all &&
  git diff HEAD --binary --no-ext-diff --no-textconv --no-color | sha256sum &&
  git ls-files --others --exclude-standard -z | xargs -0 -r sha256sum -- &&
  chezmoi status | sha256sum &&
  chezmoi diff --no-pager --use-builtin-diff | sha256sum
} | sha256sum
```

`chezmoi diff` without `--exclude=scripts` includes the rendered bodies of the scripts that will run, and the Git parts cover the content of uncommitted and untracked source files, such as a second edit to an already modified file. Files ignored by Git that templates read are not covered.

```sh
chezmoi apply
chezmoi verify --exclude=scripts
chezmoi diff --exclude=scripts
```

If the apply fails, verification fails, or the last command still prints differences, do not report success. Report the error output and stop.

Whenever this skill stops before step 7, including in step 6, go to step 8 and report step 7 as "not run" (or "not applicable" outside Windows).

## 7. Install and align winget packages

Run this step on Windows only. On any other host, including WSL, report it as "not applicable" and go to step 8. When step 6 stopped, including when the user chose to stop, did not approve the apply, or did not approve it again, skip this step and report it as "not run".

Otherwise run it after every step 6, both when the apply succeeded and when it was skipped because nothing changed, even if the `tools` script already ran `winget import`. This restores packages that were removed while `winget.json` stayed the same. The import uses `--no-upgrade --ignore-unavailable` with the full manifest. It skips installed packages regardless of their pinned versions. Step 7.4 upgrades older installed packages to their pins. The request to sync authorizes import and pinned upgrades. Confirm readiness separately immediately before each launch when its pre-launch check cannot rule out installers. Follow shared `AGENTS.md` "Interaction / Autonomy", including when prompts may appear later or never appear.

Both the 7.2 import and the tools import use the full manifest. If an external change outside the shared lock, such as a manual uninstall during sync, creates a missing package after a conclusive check, the import can start an installer. By the user's decision to accept this risk, keep the package state stable during sync. Handle any unexpected prompt under the shared rule.

Run this step in PowerShell 7.4 or later (`pwsh`), which reports the full `winget` exit codes, and read the package IDs with `ConvertFrom-Json` rather than jq, which prints CRLF line endings on Windows. Run `winget` through the path that `Get-Command` resolves, and accept an exit code only from the process that produced it.

### 7.1 Fix the manifest and scripts

Use PowerShell 7.4 or later for byte-preserving native stdout redirection. Run from the checkout and set the synced commit from step 2 or 5. Set the approved working manifest blob ID from step 1, or use an empty string when there was no such approval.

```powershell
$ErrorActionPreference = 'Stop'
$syncedCommit = '<synced commit>'
$approvedWorkingManifestBlob = '<approved working manifest blob ID, or empty>'
$branch = git symbolic-ref --short HEAD
if ($LASTEXITCODE -ne 0 -or $branch -ne 'master') { throw 'The checkout is not on master.' }
$headCommit = git rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $headCommit -ne $syncedCommit) { throw 'The checkout moved since sync.' }
$repositoryRoot = git rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0) { throw 'The checkout root is unavailable.' }
$wingetWorkDirectory = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) "dotfiles-sync-winget-$([guid]::NewGuid())")).FullName
$wingetConfig = Join-Path $wingetWorkDirectory 'winget.json'
Copy-Item -LiteralPath (Join-Path $repositoryRoot 'winget.json') -Destination $wingetConfig
$manifestBlob = git hash-object --no-filters -- $wingetConfig
if ($LASTEXITCODE -ne 0) { throw 'Cannot hash the manifest copy.' }
$syncedManifestBlob = git rev-parse --verify "${syncedCommit}:winget.json"
if ($LASTEXITCODE -ne 0 -or $manifestBlob -notin $syncedManifestBlob, $approvedWorkingManifestBlob) {
  throw 'The manifest copy differs from the synced and approved blobs.'
}
"$wingetConfig $manifestBlob"
$packages = @((Get-Content -LiteralPath $wingetConfig -Raw | ConvertFrom-Json).Sources.Packages)
if (-not @($packages | Where-Object PackageIdentifier).Count) { throw 'The manifest has no package IDs.' }

$scriptPaths = @(
  'link-targets/agents/skills/dotfiles-sync/scripts/WingetOperation.ps1'
  'link-targets/agents/skills/winget-upgrade/scripts/Invoke-WingetUpgrade.ps1'
)
foreach ($scriptPath in $scriptPaths) {
  $sourceObject = "${syncedCommit}:$scriptPath"
  $expectedBlob = git rev-parse --verify $sourceObject
  if ($LASTEXITCODE -ne 0) { throw "Missing synced script: $scriptPath" }
  $copyPath = Join-Path $wingetWorkDirectory (Split-Path -Leaf $scriptPath)
  git --no-pager show --no-ext-diff --no-textconv $sourceObject > $copyPath
  if ($LASTEXITCODE -ne 0 -or (Get-Item -LiteralPath $copyPath).Length -eq 0) { throw "Cannot copy $sourceObject" }
  $actualBlob = git hash-object --no-filters -- $copyPath
  if ($LASTEXITCODE -ne 0 -or $actualBlob -ne $expectedBlob) { throw "Invalid script copy: $copyPath" }
  "$copyPath $expectedBlob"
}
```

Record the directory and the blob IDs of the manifest and both scripts. If 7.1 succeeded during step 6, reuse its directory and verified copies only while `HEAD` is the synced commit and each copy's blob ID matches the one recorded in 7.1. Otherwise run 7.1 again. If 7.1 fails in step 7, stop before 7.2. Run the following preamble in the same pwsh process immediately before each stage below. Substitute the directory and the script blob IDs from the previous block. A missing, empty, or mismatched script copy stops the stage before it can start winget.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$wingetWorkDirectory = '<step directory>'
$expectedScriptBlobs = @{
  'WingetOperation.ps1' = '<verified helper blob ID>'
  'Invoke-WingetUpgrade.ps1' = '<verified upgrade blob ID>'
}
foreach ($entry in $expectedScriptBlobs.GetEnumerator()) {
  $copyPath = Join-Path $wingetWorkDirectory $entry.Key
  if ((Get-Item -LiteralPath $copyPath).Length -eq 0) { throw "Empty script copy: $copyPath" }
  $actualBlob = git hash-object --no-filters -- $copyPath
  if ($LASTEXITCODE -ne 0 -or $actualBlob -ne $entry.Value) { throw "Invalid script copy: $copyPath" }
}
$wingetConfig = Join-Path $wingetWorkDirectory 'winget.json'
$upgradeScript = Join-Path $wingetWorkDirectory 'Invoke-WingetUpgrade.ps1'
$wingetLockPath = Join-Path $env:LOCALAPPDATA 'dotfiles-sync/winget-operation.lock'
. $upgradeScript
. (Join-Path $wingetWorkDirectory 'WingetOperation.ps1')
```

### 7.2 Import

Generate a fresh GUID with `[guid]::NewGuid().ToString()` for each pre-check and for each of steps 7.2, 7.3, and 7.4. Record it as that operation's ID. Before import, run the 7.3 query block in check-only mode with its own ID and the verified preamble. Repeat this check after step 6 because apply may have imported packages. Use the following decision with that query ID. Stop step 7 on `pending` or `not-run` under 7.5. For any other outcome, confirm readiness immediately before import unless the check conclusively found zero missing packages.

```powershell
$preCheckId = '<pre-import query operation ID>'
$preCheckBase = Join-Path $wingetWorkDirectory $preCheckId
$preCheckOutcome = Read-WingetOutcome "$preCheckBase.exit"
$importNeedsReadiness = $true
if ($preCheckOutcome -eq 'completed') {
  try {
    $preChecks = Get-Content -LiteralPath "$preCheckBase.query.json" -Raw | ConvertFrom-Json -NoEnumerate
    $importNeedsReadiness = -not ($preChecks -is [array] -and $preChecks.Count -gt 0 -and
      @($preChecks | Where-Object { $null -eq $_.ExitCode -or $_.ExitCode -ne 0 }).Count -eq 0)
  } catch { $importNeedsReadiness = $true }
}
```

A nonzero, missing, or failed check cannot establish an installer-free import. Run the preamble and the import in a background pwsh process. Record the task ID and wait for the process to exit and the operation-specific outcome to be published.

```powershell
$operationId = '<import operation ID>'
$logBase = Join-Path $wingetWorkDirectory $operationId
Invoke-WingetOperation $wingetLockPath 'import' $operationId $wingetWorkDirectory {
  try {
    $winget = (Get-Command winget -CommandType Application | Select-Object -First 1).Source
  } catch {
    "$_" | Set-Content -LiteralPath "$logBase.start-error"
    return 'start-failed'
  }
  Invoke-WingetImport $winget $wingetConfig $logBase
}
```

After the background process exits, read `<import operation ID>.exit` in the step directory with `Read-WingetOutcome`. For each stage this helper gives precedence to the `.exit.lock-retained` marker. A `pending` result from the wrapper or a reported lock release failure takes precedence over a numeric or completed outcome. `not-run` means a live lock owner or the `winget.exe` guard blocked the operation. `pending` means the previous operation needs recovery. `start-failed` identifies the start-error log. A numeric outcome is the import process's exit code.

A missing or empty outcome after the background task stops means Pending, as does an operation still running at the wait limit. Keep each wait under about 30 minutes. Report the task ID, the operation ID and directory, and recorded process identity if present. Keep the logs and manifest. Never stop an active installer, winget, or its background task, or start another winget operation while the outcome is pending.

### 7.3 Check every package

After the import task exits with a numeric or `start-failed` outcome and the lock was released, run the preamble and the check in the foreground. Set `$checkOnly` to `$true` only for the pre-import checks in steps 6 and 7.2. Set it to `$false` after import so the same query operation also records pre-alignment classification. In `<query operation ID>.query.json`, an exit code of 0 means installed, -1978335212 (0x8A150014) means missing, and any other or missing exit code means the check failed.

```powershell
$operationId = '<query operation ID>'
$checkOnly = $false
$logBase = Join-Path $wingetWorkDirectory $operationId
# Capture post-import classification under the same lock as the package checks.
Invoke-WingetOperation $wingetLockPath 'query' $operationId $wingetWorkDirectory {
  try {
    $winget = (Get-Command winget -CommandType Application | Select-Object -First 1).Source
    $packages = @((Get-Content -LiteralPath $wingetConfig -Raw | ConvertFrom-Json).Sources.Packages)
    $packageIds = @($packages.PackageIdentifier)
    if (-not $packageIds.Count) { throw 'The manifest has no package IDs.' }
    $checks = foreach ($packageId in $packageIds) { Get-WingetPackageCheck $winget $packageId $logBase }
    ConvertTo-Json -InputObject @($checks) | Set-Content -LiteralPath "$logBase.query.json"
  } catch {
    "$_" | Set-Content -LiteralPath "$logBase.query-error"
    return 'failed'
  }
  if (-not $checkOnly) {
    try {
      if (@($checks | Where-Object { $_.ExitCode -notin 0, -1978335212 }).Count) { throw 'A package check was inconclusive.' }
      $installed = Get-InstalledWingetVersions $winget "$logBase.pre-alignment-export.json"
      $confirmed = @($checks | Where-Object ExitCode -eq 0 | ForEach-Object PackageId)
      $preScopeDirectory = (New-Item -ItemType Directory -Path "$logBase.pre-alignment-scopes").FullName
      $preAlignment = @(Get-WingetAlignment $packages $confirmed $installed $preScopeDirectory)
      Write-WingetBatchFile "$logBase.pre-alignment.json" (ConvertTo-Json -InputObject $preAlignment)
    } catch {
      # Classification evidence is separate from the package-check outcome.
      "$_" | Set-Content -LiteralPath "$logBase.pre-alignment-error" -ErrorAction Continue
    }
  }
  return 'completed'
}
```

### 7.4 Align installed packages to the pinned versions

After a numeric import outcome and a `completed` query outcome, determine readiness using the 7.3 classification file. Only a readable array with no `Upgrade` or `Unknown` and no classification failure allows launch without confirmation.

```powershell
$queryOperationId = '<query operation ID>'
$preAlignmentBase = Join-Path $wingetWorkDirectory $queryOperationId
$alignmentNeedsReadiness = $true
try {
  $preAlignment = Get-Content -LiteralPath "$preAlignmentBase.pre-alignment.json" -Raw | ConvertFrom-Json -NoEnumerate
  $alignmentNeedsReadiness = (Test-Path -LiteralPath "$preAlignmentBase.pre-alignment-error") -or
    $preAlignment -isnot [array] -or @($preAlignment | Where-Object Classification -notin 'Match', 'Ahead').Count -gt 0
} catch { $alignmentNeedsReadiness = $true }
```

If readiness is required, confirm it immediately before alignment and set the launch mode to `confirmed`. Explain that machine-scope targets request UAC once from a non-elevated shell and that installers can show separate prompts. Otherwise set the mode to `no-installers`, which limits targets to the empty set of pre-classified upgrades. Run the preamble and alignment in a background pwsh process. Use the same wait and recovery rules as for the import. The helper holds the lock through export, both scope queries, the upgrade, per-copy confirmation, and outcome publication. Use the export version for an ID installed in only one scope. When both scopes have a copy, classify each copy using its own list output. An inconclusive scope or version is Unknown. An elevated sync leaves user copies NotRun and reports targeted user copies as NotReached. Run sync from a non-elevated shell to reach those copies.

| Classification | Meaning |
| --- | --- |
| Match (一致) | Installed and pinned versions are equal after padding to four numeric parts. |
| Upgrade (更新対象) | The installed version is older than the pin. |
| Ahead (ずれ) | The installed version is newer and remains installed. |
| Unknown (版不明) | The installed or pinned version is missing or cannot be compared. |

```powershell
$importOperationId = '<import operation ID>'
$queryOperationId = '<query operation ID>'
$operationId = '<alignment operation ID>'
$alignmentLaunchMode = '<confirmed or no-installers>'
if ($alignmentLaunchMode -notin 'confirmed', 'no-installers') { throw 'Set the alignment launch mode before running.' }
$logBase = Join-Path $wingetWorkDirectory $operationId
$importOutcome = Read-WingetOutcome (Join-Path $wingetWorkDirectory "$importOperationId.exit")
$queryOutcome = Read-WingetOutcome (Join-Path $wingetWorkDirectory "$queryOperationId.exit")
if ($importOutcome -notmatch '^-?[0-9]+$' -or $queryOutcome -ne 'completed') {
  $skippedDirectory = (New-Item -ItemType Directory -Path (Join-Path $wingetWorkDirectory $operationId)).FullName
  Write-WingetOutcome (Join-Path $skippedDirectory "$operationId.exit") 'not-run'
  Write-Warning 'Alignment preconditions were not met. Report any upstream pending stage separately.'
  return
}
$checks = Get-Content -LiteralPath (Join-Path $wingetWorkDirectory "$queryOperationId.query.json") -Raw | ConvertFrom-Json
$confirmed = @($checks | Where-Object ExitCode -eq 0 | ForEach-Object PackageId)
$packages = @((Get-Content -LiteralPath $wingetConfig -Raw | ConvertFrom-Json).Sources.Packages)
Invoke-WingetOperation $wingetLockPath 'align' $operationId $wingetWorkDirectory {
  param($operationDirectory)
  $outcome = 'completed'
  try {
    $winget = (Get-Command winget -CommandType Application | Select-Object -First 1).Source
    $installed = Get-InstalledWingetVersions $winget "$logBase.before.json"
  } catch {
    "$_" | Set-Content -LiteralPath "$logBase.export-error"
    return 'export-failed'
  }
  # Keep the upgrade work directory empty until its script has started.
  $scopeDirectory = (New-Item -ItemType Directory -Path "$logBase.scope-before").FullName
  $classification = @(Get-WingetAlignment $packages $confirmed $installed $scopeDirectory)
  $targets = @($classification | Where-Object Classification -eq 'Upgrade')
  if ($alignmentLaunchMode -eq 'no-installers') {
    # Intersect current targets with the conclusive empty set of pre-classified copies.
    $preclassifiedTargetCopies = @()
    foreach ($target in $targets) { $target.Reason = 'Classification changed after the check. Deferred to the next sync.' }
    $targets = @($targets | Where-Object { "$($_.PackageId):$($_.Scope)" -in $preclassifiedTargetCopies })
  }
  if ($targets.Count) {
    $global:LASTEXITCODE = $null
    # Select only the copies classified older, even when another copy has the same ID.
    $targetCopies = @($targets | ForEach-Object { "$($_.PackageId):$($_.Scope)" })
    & $upgradeScript -PackageId @($targets.PackageId) -TargetCopy $targetCopies -VersionManifest $wingetConfig -WorkDirectory $operationDirectory *> "$logBase.upgrade.log"
    $upgradeExitCode = $LASTEXITCODE
    $upgradeExitCode | Set-Content -LiteralPath "$logBase.upgrade-exit"
    Move-Item -LiteralPath $scopeDirectory -Destination (Join-Path $operationDirectory 'scope-before')
    $upgradeState = Get-WingetUpgradeState $operationDirectory $upgradeExitCode
    $resultPath = Join-Path $operationDirectory 'result.json'
    if ($upgradeState -ne 'completed') {
      if ($upgradeState -eq 'not-started') { Set-WingetAlignmentResults $targets @{} $resultPath }
      ConvertTo-Json -InputObject $classification | Set-Content -LiteralPath "$logBase.alignment.json"
      if ($upgradeState -eq 'not-started') { return 'start-failed' }
      Write-Warning 'Upgrade completion is unknown. Keep the lock and check the worker and installers.'
      return 'pending'
    }
    $installedAfter = Get-WingetScopedVersions @($targets.PackageId) $operationDirectory
    Set-WingetAlignmentResults $targets $installedAfter $resultPath
  } else {
    Move-Item -LiteralPath $scopeDirectory -Destination (Join-Path $operationDirectory 'scope-before')
  }
  ConvertTo-Json -InputObject $classification | Set-Content -LiteralPath "$logBase.alignment.json"
  return $outcome
}
```

After the background process exits, use `Read-WingetOutcome` on `<alignment operation ID>.exit` in the alignment subdirectory. Read `<alignment operation ID>.alignment.json` in the step directory when available. Per-copy confirmation queries require a known completed upgrade batch. If the worker might have stopped during an upgrade, keep the lock and stop all winget operations for this sync. Report `Skipped` with Match (一致) as its classification and its reason. Report reach separately. A targeted copy is NotReached (未到達) if it was `NotRun` or its confirmation is missing or differs from the pin. If the batch failed before starting, use the available per-copy results and reasons without running confirmation queries. Report `RebootRequired` and `BlockedByPin` separately. When retrying after completion, use a new operation ID and take a fresh export under the lock.

### 7.5 Outcome and recovery

- **Pending:** a stage reports `pending`, a started operation has no complete outcome, or the wrapper could not confirm lock release. An elevated worker that exits during request validation can also leave the batch pending because it leaves no proof of completion. Check the task and lock, then keep the step directory and any operation directory referenced by the lock. Report the observed outcome and remaining lock in step 8.
- **Not run:** the preconditions were unmet, or a lock or the winget.exe guard blocked a stage. Report that stage and stop winget operations. A live lock owner is already running a cooperating operation.
- **Failed:** the manifest check stopped the step, import failed to start or returned a nonzero exit code, the upgrade failed before starting, a package check failed, an export failed, or a targeted upgrade did not reach the pin. Include any classifications and results that were obtained.
- **Partly missing:** the import returned zero and finished checking, but some packages are missing. Report their IDs even if eligible packages aligned.
- **Completed:** report every package's check, classification, and alignment result when applicable. Include packages ahead of the pin or with an unknown version as such. Note any copies deferred because their classification changed after the pre-launch check.

A lock left after its owner exits is pending even when its matching outcome exists. An unreadable lock may still be getting written. The helper retries once after a short wait, then treats it as pending if it remains unreadable. After the verified preamble, run `Show-PendingWingetOperation -LockPath $wingetLockPath -IncludeProcessEvidence` to report the lock and process evidence. Before manual release, confirm the wrapper, any elevated worker, winget.exe, and all related installers have ended. Treat uncertain elevated-worker liveness as live, including access denied when checking its start time. Keep the lock pending when any process cannot be verified. Wait for installers to finish, or recheck the state after restarting Windows. Once all related processes are confirmed stopped, let the user decide whether to remove the lock. If the user removes it, start the sync again. Preserve the pending operation directory and logs while recovery is unresolved. The lock coordinates dotfiles-sync and the tools script. Manual winget commands and other tools can run independently.

## 8. Report

- The starting branch, and the starting and final `master` commits.
- The Renovate run and its outcome. For a Renovate PR, report its URL and state, and list the merged aqua and winget changes from `gh pr diff <number> -R "$REPO"`. Otherwise report "no updates", "update failed", or "package update not included", as applicable.
- What `chezmoi apply` changed, which scripts ran, and the verification result.
- The winget outcome from step 7, or "not applicable" or "not run". Include the import exit code and each package's installation status. For each copy, report its scope, pinned and observed versions before and after alignment when available, classification and reach result, `Skipped` or `NotRun` with the reason, and any reboot or pin status. Include copies deferred because classification changed after the check. Give the log paths and explain start and export failures from their logs. For pending work, also report the operation ID, directory, task ID if available, lock status, and process evidence from 7.5.
- Anything skipped or left for the user, such as working-tree changes kept in step 1.

Delete the temporary files this skill created once its operations and lock release are confirmed. If a lock remains, keep any step or work directory it references, including `worker.pid`, `elevation.state`, `machine.state`, `upgrade.state`, operation outcomes, and logs. If the lock is unreadable and could refer to this step, preserve the entire step directory. Report the lock path and the preserved directories.
