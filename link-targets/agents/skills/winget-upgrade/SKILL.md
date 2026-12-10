---
name: winget-upgrade
description: List and apply winget package upgrades on Windows with a single UAC approval, excluding packages pinned in `winget.json` by default and packages the user wants to keep. Use for requests such as `wingetで更新して` (upgrade with winget), `wingetのアップデート` (winget updates), or listing apps that winget can upgrade. Not for aqua-managed CLI tools, editing `winget.json`, or non-Windows hosts.
---

# winget upgrade

Windows only. This skill changes installed software, so act only within what the user asked for. When the user asked only for a list, stop after step 2.

## 1. List upgrades and pins

```powershell
winget upgrade --disable-interactivity --accept-source-agreements
winget pin list --disable-interactivity
```

Read the package IDs from `~/.dotfiles/winget.json` if it exists. If it exists but cannot be read, report that and stop before upgrading. Present a table with name, ID, installed version, and available version, and mark the IDs listed in `winget.json` as pinned by dotfiles. Mention how many packages a winget pin holds back. If a column is truncated (an ID ending in `…`), get the full ID with `winget show --name "<name>"` before using it.

## 2. Check overlaps with aqua

Run this step when `~/.dotfiles/aqua.yaml` exists.

- An `aqua.yaml` entry alone does not make a winget package a duplicate. Check which executable actually runs with `(Get-Command <exe> -All).Source` and `aqua which <exe>`. It is a real duplicate only when aqua provides the executable on Windows, that is, the resolved path is under `aquaproj-aqua`.
- Some aqua packages are unavailable on Windows x64 and fall back to the winget installation (for example AWS CLI and aws-vault). Those stay winget-managed.
- During `chezmoi apply`, the Windows tools script imports missing packages at the versions pinned in `~/.dotfiles/winget.json` and skips installed packages. A later dotfiles sync also restores missing packages. Do not uninstall such a package unless the user also wants `winget.json` changed, which is a separate repository change.
- Report real duplicates. Uninstall one only when the user asks, with `winget uninstall --id <id> --exact`, and then confirm the aqua executable resolves first.

## 3. Decide what to leave out

- **Pinned by dotfiles:** exclude these IDs from step 4 unless the user explicitly selects the packages to upgrade. Tell the user that the next dotfiles sync reports an installed version above its pin as `ずれ` and keeps that newer version.
- **One-off exclusion:** leave the package out of the ID list in step 4. Do not add a temporary pin for this: an interrupted run would leave the pin behind, and it would be indistinguishable from a lasting one.
- **Lasting hold** (for example a version a product depends on): add `winget pin add --id <id> --exact --blocking` only when the user asks for it.
- Never remove an existing pin unless the user asks.

## 4. Upgrade in one elevated run

Set `$selectedPackageIds` to the selected IDs as one comma-separated string. Tell the user that one UAC prompt will appear, then run the bundled script in the background, because installs can outlast the tool timeout:

```powershell
pwsh -NoProfile -File "$HOME/.agents/skills/winget-upgrade/scripts/Invoke-WingetUpgrade.ps1" -PackageId $selectedPackageIds
```

The script:

- starts one elevated PowerShell process for all packages (or runs in-process when the caller is already elevated) and upgrades them one at a time;
- writes one UTF-8 log per package to a new `winget-upgrade-*` directory under the temporary directory, records the upgrade process ID and UTC start time in `worker.pid`, and prints a summary with the status of each package: `Upgraded`, `NoUpgradeAvailable`, `BlockedByPin`, `NotInstalled`, or `Failed`;
- reports the error and the packages already finished when the elevated process stops partway.

Exit codes: `0` when every package was upgraded or had no applicable upgrade, `1` when at least one package is `BlockedByPin`, `NotInstalled`, or `Failed` or the run stopped partway, and `2` for invalid input, declined elevation, or no result at all. When `pwsh` comes from aqua, a following `aqua failed ... exit status 1` (or `2`) line only repeats the script's exit code.

The optional `-VersionManifest <path>` mode is used by dotfiles-sync for exact upgrades to the versions in the supplied copy of `winget.json`. It validates every requested version before requesting elevation. An absent ID or missing or invalid version returns exit code `2`.

The script does not retry. Check `upgrade.state` in the log directory before follow-up winget commands. If completion is unknown, keep the logs and verify that the worker and installers have ended before continuing. For a `Failed` package in a completed batch, read its log first. If the installer refused to run elevated, rerun only that package from a non-elevated shell and tell the user it may show its own UAC prompt. For a latest-version upgrade, use `winget upgrade --id <id> --exact`. For a pinned upgrade, use `winget upgrade --id <id> --exact --version <pinned version> --source winget`.

Do not stop the script or winget while a package is installing. Stopping an installer midway can leave the package half-installed.

## 5. Verify and report

If the worker or installer state is still unresolved, report the batch as pending and preserve the log directory. Resume verification after all related processes have ended.

- Run `winget upgrade` again. An app whose log says it must restart to finish the upgrade (Microsoft Teams, for example) keeps showing the old version until it restarts. Report that instead of upgrading again.
- Report the result for each package from the summary. For a `Failed` package, read its log and report the cause.
- Delete the log directory after reporting unless the user asks to keep it.
