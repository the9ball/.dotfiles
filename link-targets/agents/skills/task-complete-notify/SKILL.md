---
name: task-complete-notify
description: Configure or troubleshoot fixed ntfy notifications for Codex Stop events and for Claude Code turn completion, failures, and requests for input.
---

# Agent turn notifications

A trusted Codex Stop hook runs [the PowerShell script](scripts/codex-stop-hook.ps1) once per invocation, without any reservation.
It sends only `Codex turn finished` followed by the local send time as `HH:mm:ss` to `https://ntfy.sh` using the process environment's `NTFY_TOPIC`. The time keeps consecutive bodies distinct, because some wearables drop a notification identical to the previous one. Claude Code uses a separate entry point described under [Claude Code](#claude-code).
Do not run it against a real topic for testing without authorization for that publish.

## Setup

1. Make PowerShell 7.4 or newer available as `pwsh.exe` on Windows or native Linux `pwsh` on WSL.
2. Merge the `Stop` entry from [the hook example](references/codex-hooks.json) into `hooks.json` in the active Codex home (`CODEX_HOME`, or the default home when unset). Preserve existing hooks. Replace the example script paths with quoted absolute paths for that execution host.
3. Ensure `NTFY_TOPIC` is inherited by Codex from its launcher. The topic must be 1–64 ASCII letters, digits, underscores, or hyphens. Never print or persist its value. Restart Codex after changing its launch environment.
4. Review and trust the hook through `/hooks` or the desktop hook settings. Verify hooks are enabled and not excluded by managed policy.

Setup is an explicit configuration change; this skill does not install, trust, or enable hooks automatically.
The checked-in chezmoi templates register this notification hook for neither Codex nor Claude Code; the Codex ones manage the GitHub authentication hook.
Do not overwrite their output wholesale. The modify templates for .codex, .codex-personal, and .codex-wsl preserve separately installed Stop entries when chezmoi is reapplied.

## Runtime contract

These rules describe the Codex entry point. The Claude Code entry point differs only where its section says so.

- Register only for `Stop`; do not add `SubagentStop`, `Interrupt`, or a second sender through `notify`. All Stop invocations, including repeated invocations after another hook requests continuation, are eligible. The entry point drains stdin asynchronously without parsing or retaining it, and ignores `stop_hook_active` and all input fields. Delivery starts independently of EOF or drain failures.
- Each invocation makes at most one application HTTP attempt. All 2xx responses succeed; redirects and non-2xx responses fail. There is no retry, watcher, state directory, TTL, UUID lookup, or cancellation API.
- The HTTP client has a 10-second total request timeout. It stops at response headers without reading the body. After delivery, the script waits at most one additional second for input draining, then exits even if the producer keeps stdin open. The synchronous hook example has a 20-second outer timeout covering process startup too.
- The script emits only `{}` and exits 0 on delivery success or failure. It never asks Codex to continue or stop. Failure before PowerShell/script startup and the host's own timeout behavior remain outside the script's control.
- No prompt, answer, thread name, transcript, path, credentials, topic, or response body is sent as message content or written to notification logs/state. The topic is necessarily part of the destination URL seen by ntfy and the network stack.
- Missing or invalid topics quietly skip sending. DNS, TLS, timeout, and HTTP errors are suppressed. Absence of an error is not proof of delivery.
- A Codex notification means only that a Stop event was reached. It does not guarantee that all work has finished or that Codex waits for the user: another hook may continue the turn, and background terminals or subagents may still be running. The Codex Stop input has no field that tells these cases apart.

## Claude Code

Register [the Claude Code entry point](scripts/claude-stop-hook.ps1) for the three events below. It uses the same sender as Codex and appends the local send time as `HH:mm:ss`. It emits only `{}` and exits 0 for every event.

| Hook input | Mode | Delivery |
| --- | --- | --- |
| `Stop` | Synchronous | Sends `Claude turn finished` when neither `background_tasks` nor `session_crons` is a non-empty array. The decision ignores `stop_hook_active`. |
| `StopFailure` | Synchronous | Sends `Claude turn failed`. |
| `PermissionRequest` | Asynchronous | Sends `Claude needs input` for prompts such as choices, plan approval, and permission dialogs. |
| Any other non-empty `hook_event_name` | Unregistered | Skips delivery. |
| Missing, unreadable, or malformed input, or missing event name | Any registered event | Falls back to `Claude turn finished`. |

The hook reads input to EOF for up to 3 seconds and parses at most 16 MiB. Oversized input is drained within that deadline. Claude delivery starts after the read step ends, with no post-delivery drain. An oversized or late payload takes the same fallback path, including during an asynchronous permission request. Hook input values stay out of the message, logs, and output.

The example's 20-second synchronous timeout covers process startup, the input read, and the 10-second HTTP deadline. `"async": true` lets Claude Code show the permission dialog without waiting for the hook. Claude Code's configured timeout does not apply to async hooks, so the 3-second input and 10-second HTTP limits inside the script bound its work.

### Claude Code setup and migration

1. Make PowerShell 7.4 or newer available as `pwsh.exe` on Windows or `pwsh` elsewhere, on the PATH of the shell that Claude Code uses to run hooks.
2. Merge the three entries in [the Claude Code example](references/claude-settings.json) into `~/.claude/settings.json`. Preserve other handlers and keys. Replace the example script path with the quoted absolute path for that host, using forward slashes so it parses in both Git Bash and PowerShell. On non-Windows hosts use `pwsh`.
3. If you use the provisional three-event setup, remove its notification handler from `PreToolUse`, add `StopFailure`, and set `"async": true` on the `PermissionRequest` command. Keep one notification handler per registered event.
4. Ensure `NTFY_TOPIC` is inherited from the Claude Code launcher under the same rules as for Codex. Start a new session after changing the hook or launch environment.

### Known limitations

- Codex has no notification for approvals, questions, or `turn.failed`. Child activity can resume a parent turn, and that parent sends a notification if it reaches `Stop`. [Issue #422](https://github.com/the9ball/.dotfiles/issues/422)
- A Claude Code question asked as ordinary text is silent while background work remains.
- In both agents, another hook can continue a turn after a `Stop` that already sent a completion notification. A language guard can therefore cause an extra early notification.
- Pressing Esc triggers no interruption notification. The user is already interacting with the session.
- In print mode (`-p`), Claude Code exits without waiting for `StopFailure` hooks, cutting off the failure notification. Shutdown can also cut off asynchronous `PermissionRequest` notifications. Print mode can fire `PermissionRequest` for an auto-denied request, so a `Claude needs input` notification from `-p` can come from a session that cannot accept input. Failure notifications were delivered in interactive testing. The child-agent launch workflows clear `NTFY_TOPIC` from their child processes.
- Claude desktop dispatch of `StopFailure` and asynchronous `PermissionRequest` remains unverified.

## Windows, WSL, and permissions

Use the same script in each environment; no Windows helper or interop state sharing is needed.
WSL support means native Linux PowerShell. Windows `pwsh.exe` launched from WSL is not a tested delivery path and requires separate environment/path verification.
`CODEX_HOME` affects where Codex loads and trusts hooks, not the script: it never reads Codex data or writes home state.

Keep inherited sandbox, permission, and proxy environment variables unchanged.
Do not strip restrictions or add permissions to make a failed send succeed.
The host must permit the script/runtime to start and HTTPS to ntfy; verify this in the exact target hook environment.
A shell test outside the sandbox does not prove a production hook can connect.

## Migration and verification

Before updating an existing installation, inventory every Codex home (.codex, .codex-personal, and .codex-wsl where used), project hook layers, inline config.toml hooks, managed requirements, enabled plugin hooks, legacy notify senders, and watcher startup registrations.
The stable script path changes old registered senders from reserved-only to every Stop; do not assume a script update causes renewed trust review. With the required configuration authorization, disable or replace obsolete senders and retain one intended Stop registration. Record only safe source labels and handler counts, never topic or raw environment/input data.
Remove obsolete arm/cancel commands and duplicate registrations within that authorized migration.
Old state is inert; do not read, migrate, or delete existing user state automatically.
No script now reads `.task-complete-notify`.

Run `pwsh -NoProfile -NonInteractive -File tests/task-complete-notify.tests.ps1` from this skill directory.
Tests use an in-memory HTTP handler and fake topic; they never publish to ntfy.
For an actual lifecycle canary, keep the topic unset and record only a boolean hook-start marker in an approved temporary directory. Do not record hook input or environment values.
Real delivery requires separate publish authorization.

Read [the design record](references/design.md) when changing this contract or investigating delivery failures.
