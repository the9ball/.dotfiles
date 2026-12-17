# Agent turn notifications: design record

The runtime contract is in [SKILL.md](../SKILL.md).
<!-- reference-kind: owner-precedence; target: link-targets/agents/skills/task-complete-notify/SKILL.md -->

## Decision

[Issue #251](https://github.com/the9ball/.dotfiles/issues/251) replaces the thread reservation workflow from [Issue #3](https://github.com/the9ball/.dotfiles/issues/3) with:
Codex Stop → PowerShell → ntfy.sh.
Duplicates and notification volume are accepted. There is no deduplication or delivery guarantee.

The original sender's fixed HTTPS endpoint, environment topic, 2xx check, redirect prohibition, and sanitized failure handling remain useful.
Its variable-message envelope and layered child processes are unnecessary.
The body ends with the local send time as `HH:mm:ss`. A health band that relays phone notifications was observed to drop a notification whose text matched the previous one, so identical fixed bodies were lost. The time comes from the local clock, not from hook input, so no prompt, answer, or path reaches the message. Two sends in the same second can still be identical.
HttpClient replaces Invoke-WebRequest to give the request a single total deadline without adding a watchdog child process.
ResponseHeadersRead avoids fetching or logging a response body.
The 20-second synchronous hook timeout also bounds runtime startup.

Reservations, UUID extraction/ownership, TTL, locks, terminal state, JSONL scanning, checkpoints, arm/cancel commands, and random-message/title diagnostics are removed.
No compatibility shim is retained: it would imply that the old reservation API still works.
The skill directory and Stop script path remain stable for existing registrations.

The Codex entry point drains redirected stdin to Stream.Null asynchronously without retaining its content: a local 1 MiB dummy-input check reproduced parent-side broken pipe when the hook exited without reading. The drain starts concurrently with HTTP delivery, which does not depend on EOF or drain success. After delivery, draining gets at most one more second; a pipe still open at process exit is closed by the process. This keeps large input moving while bounding a producer that never closes its pipe. Dot-sourced function callers omit input unless they deliberately supply a stream, so tests never consume their runner's stdin. This is transport handling, not identity validation or state management. Event selection belongs to the Stop registration, not an inferred transcript source.
Other hooks may continue the turn, producing more Stop invocations and notifications; this sender emits no continuation decision.
It must not also be registered as SubagentStop. Interrupted turns have no separate notification registration.

## Evidence and uncertainty

- [Official hook documentation](https://learn.chatgpt.com/docs/hooks) describes concurrent matching hooks, additive sources, hook trust, Stop continuation, and Windows command overrides. The example uses only Stop and an empty JSON response.
- [Issue #3's 2026-09-11 canary](https://github.com/the9ball/.dotfiles/issues/3#issuecomment-5633214614) observed a real CLI Stop, inherited CODEX_HOME/NTFY_TOPIC, and a successful non-publishing HEAD request. It did not establish delivery in every current permission profile.
- At the start of this change, the inspected Windows user-home hooks.json files contained PreToolUse but no Stop entry. This establishes missing registration in those files, not absence of hooks in every other source or the cause of all historical failures.
- The old hook required valid identity fields and a helper process, then depended on same-home session metadata, reservation state, locks, and another notifier process. Those are possible failure points; no trace establishes which caused past lost notifications.
- The tracked permission profiles restrict networking. Actual hook enforcement and inherited sandbox/proxy settings must be checked in the target environment; the sender never removes those variables.
- Native WSL PowerShell avoids cross-OS topic and path translation. It requires an installed Linux PowerShell 7.4+. This is a deployment prerequisite, not an automatic dependency installation.
- Hook configuration remains opt-in to avoid silently beginning external transmission. Merge and trust the example in each actual Codex home. Do not apply production settings as part of offline tests.

## Validation boundary

The offline suite checks all 2xx boundaries, redirects/non-2xx, missing/invalid topics, cancellation by a real HttpClient deadline against an in-memory delayed handler, transport exceptions, fixed request content, no extra headers, generic output, repeated calls without state, and independent process cases for normal input, a pipe held open without EOF, and 1 MiB input. Process tests allow 30 seconds for cold startup and bound asynchronous writes as well as exit. Home-isolation checks use unique absolute temporary paths.
These tests do not establish real ntfy delivery, current Codex lifecycle dispatch, device display, every permission profile, or WSL operation when native PowerShell is unavailable.
Keep those limits explicit in the implementation/PR verification record.

The WSL hooks source uses the same modify template as both Windows homes, preserving unrelated Stop handlers instead of replacing the whole file. Isolated chezmoi tests render Linux and Windows dummy environments and verify Stop preservation, a single managed auth handler, and byte-stable reapplication for all three homes. No production chezmoi apply is performed by these tests.

## Codex Stop as a completion signal

A Codex re-check on 2026-11-10, prompted by the Claude Code findings below, kept `Stop` for Codex but limited what it means. The Stop input schema embedded in Codex CLI 0.167.0 has nine required fields (`hook_event_name`, `cwd`, `session_id`, `turn_id`, `model`, `permission_mode`, `last_assistant_message`, `transcript_path`, `stop_hook_active`) and none that reports background work. The same binary contains background terminals, subagents, agent-message wakeups, and Stop continuation, so a Stop notification can precede the end of all work. The legacy `notify` event `agent-turn-complete`, `SubagentStop`, `SessionEnd`, and terminal notifications showed no evidence of a better completion signal. These findings come from static inspection of the CLI, not from runtime experiments; the desktop app and the WSL CLI were not inspected. A Codex notification is therefore documented as "Stop reached", not "all work finished".

## Claude Code

Claude Code uses synchronous `Stop` and `StopFailure` handlers and an asynchronous `PermissionRequest` handler. All three use `claude-stop-hook.ps1`, which dot-sources the Codex script. The sender's case-sensitive `-Source` and `-Kind` sets produce fixed messages for completion, failure, and input requests. `Finished` is the default kind, so the Codex entry point keeps its existing command and body. Both entry points emit `{}` and exit 0.

The `PermissionRequest` registration covers choice prompts, plan approval, and permission dialogs. Dropping the provisional `PreToolUse` notification eliminates duplicate sends for choices and plan approval. Async delivery keeps the permission dialog independent of HTTP. The hook's own 3-second read and 10-second request limits apply to async delivery. Claude Code can terminate a pending async hook during `-p` shutdown.

A `Stop` sends only when neither `background_tasks` nor `session_crons` is a non-empty array. The hook ignores `stop_hook_active` so a later Stop can still notify if a different hook continued the turn while work was pending. An eligible Stop can send before another hook continues the turn. Missing, malformed, oversized, or late input and missing event names fall back to `Claude turn finished`. The entry point drains oversized input within its read deadline. Unknown non-empty event names skip delivery. Hook input values stay out of messages, logs, and output.

### Event evidence

- In Claude Code 2.1.346 interactive runs, `AskUserQuestion` and `ExitPlanMode` both fired `PreToolUse` and `PermissionRequest`, producing two notifications in the provisional configuration. Bash fired `PermissionRequest` when it displayed a permission dialog. Auto-approved Bash skipped that event. Esc fired only `Interrupt`, and an authentication error fired only `StopFailure`. [Issue #421 investigation record 3](https://github.com/the9ball/.dotfiles/issues/421#issuecomment-7728274533)
- In Claude Code print mode (`-p`), completion and ordinary text questions fired `Stop`, while an API error fired only `StopFailure`. Earlier desktop tests observed the two Stop events around background subagent work, but the `Notification` event with the `idle_prompt` matcher did not fire. [Issue #421 investigation record 1](https://github.com/the9ball/.dotfiles/issues/421#issuecomment-7727379050) In stage 1 S7, a turn that left a background Bash running reported it in `background_tasks`. When Bash completion resumed the turn, the next Stop reported an empty array. [Issue #421 stage 1 S7](https://github.com/the9ball/.dotfiles/issues/421#issuecomment-7770048848)
- In Claude Code 2.1.346 print mode (stage 1), `model_not_found` fired `StopFailure`, but Claude Code killed the hook when `claude -p` exited. A probe hook wrote a marker immediately, while a probe that waited 3 seconds did not write its marker. The failure notification did not arrive. [Issue #421 stage 1](https://github.com/the9ball/.dotfiles/issues/421#issuecomment-7770048848)
- In an interactive Claude Code 2.1.346 session (U1) using the example registrations, `StopFailure` (`model_not_found`) delivered `Claude turn failed` about 1 second after the event. With asynchronous `PermissionRequest`, `AskUserQuestion`, a Bash permission dialog, `ExitPlanMode`, and Bash after plan approval each delivered exactly one `Claude needs input` within about 1 second. Auto-approved Bash delivered no notification. Esc fired only `Interrupt` and delivered no notification. [Issue #421 U1](https://github.com/the9ball/.dotfiles/issues/421#issuecomment-7796574330)
- In Codex 0.177.4, a `turn.failed` ending did not fire Stop and Stop input carried no failure indicator. `PermissionRequest` fired before `auto_review`, and there was no hook for waiting on a question. Codex uses only Stop for notifications. [Issue #421 investigation record 2](https://github.com/the9ball/.dotfiles/issues/421#issuecomment-7727686712) [Issue #422](https://github.com/the9ball/.dotfiles/issues/422)

### Claude Code validation boundary

The offline suite checks routing, all four fixed bodies, case-sensitive sender arguments, background suppression, continuation, fail-open behavior, bounded input, process exit and output, and the three example registrations including async mode. The tests use an in-memory HTTP handler for message assertions and disable delivery in child process tests. Lifecycle dispatch and ntfy delivery require separate runs. Print mode can use a synchronous permission hook to exercise routing and delivery. Print mode cannot validate `StopFailure` delivery because Claude Code cuts off the hook at exit. The interactive U1 run validated delivery for `StopFailure` and asynchronous `PermissionRequest`. Desktop dispatch of `StopFailure` and asynchronous `PermissionRequest`, native WSL PowerShell, and Codex app-server behavior remain unverified for this change.

Merge [the example](claude-settings.json) manually into `~/.claude/settings.json`. Its script path uses forward slashes for both Git Bash and PowerShell. Chezmoi does not register notification hooks.
