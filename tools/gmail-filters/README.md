# Gmail filter additions

These tools run on Linux (including WSL2) with Python 3.12 or newer, uv, and the
Bitwarden CLI (`bw`); the repository's `aqua.yaml` installs `uv` and `bw`.
`sync_filters.py` adds addresses from Bitwarden `gmail-label` specifications to existing filters.
It does not remove addresses. Forwarding filters are blocked.

For `sync_filters.py`, read the shared [gmail-label format](#gmail-label-の書き方)
before preparing Bitwarden input.

Use a private working directory (`chmod 700`) outside the repository, on a Linux
filesystem. Keep the desktop OAuth client JSON there with mode 600. Windows `/mnt/c` files are refused.
Enable Gmail API and configure yourself as a test user of the desktop OAuth
client. The requested scopes are `gmail.settings.basic` and `gmail.labels`.
Authorization uses a loopback callback with state and PKCE, waits at most 180
seconds, and prints a URL for your Windows browser. The settings template enables
an [access-token cache](#access-token-cache); with no cache configured, tokens stay
in memory and revocation is attempted at exit.

For the first setup, set `SCRIPT_PATH` to the directory of these tools in your checkout
and link the launcher into your working directory. The link keeps later commands short;
the tool still runs in, and reads its settings from, the directory you start it in.

```sh
SCRIPT_PATH=~/.dotfiles/tools/gmail-filters
ln -sT -- "$SCRIPT_PATH/gmail-filters.sh" gmail-filters
```

Create a private settings file from the template in your working directory.
All three keys are optional.
`client-secret` is the path to the OAuth client JSON. Relative paths are based on
the working directory. The tool uses paths literally, including `~` and variables.
Command-line options override settings. Supply `--domain` and `--client-secret`
when the file does not provide them. Pass `--confirm` on the command line.

If `gmail-filters.toml` already holds a legacy token cache, follow the
[cache migration instructions](#access-token-cache) first. The setup
command refuses an existing regular file or a dangling symlink.

```sh
(umask 077; set -C; cat "$SCRIPT_PATH/gmail-filters.toml.example" > gmail-filters.toml)
```

Edit `domain` and `client-secret` in `gmail-filters.toml`, then run `plan`.
The template also saves the access token in `token-cache.json`, so `apply` can reuse
the authorization from `plan`. To keep tokens in memory instead, run `logout` if a
cache exists, then remove the `token-cache` line.

```sh
./gmail-filters plan
```

With an already unlocked Bitwarden CLI, `plan` and `apply` run `bw sync` and then
`bw list items`. The commands inherit the environment, including `BW_SESSION`.
Each command has its own 120-second limit (`bitwarden.COMMAND_TIMEOUT`), which
starts after launch and excludes the wait for the killed child to exit. On timeout
or interruption by Ctrl-C (SIGINT), SIGTERM, or SIGHUP, the tool kills the process
group and waits for the child to exit. Interruptions report `INTERRUPTED` with exit 2 after
cleanup. An already ignored SIGHUP stays ignored. If the OS stalls launch or
the exit wait, for example on unavailable storage, timeout and interrupt
handling can proceed only after that step returns. The working-directory lock
stays held meanwhile.

Omit `--report` to publish a new
`report-<command>-<UTC timestamp>.txt` and print its name after `REPORT`.
Reports are never overwritten.

A pipe or redirected input file without `--stdin` is refused with
`STDIN_OPTION_REQUIRED`. With `--stdin`, the tool reads item-list JSON and
bypasses Bitwarden. To use the built-in Bitwarden read without a terminal,
redirect stdin from `/dev/null` (`</dev/null`).

```sh
bw sync && bw list items | ./gmail-filters plan --stdin \
  --domain example.com --client-secret client_secret.json --report report-01.txt
```

Read the private report and retain an independent Gmail XML export before applying.
Repeat the command with `apply`, a fresh report filename, and `--confirm` followed
by the full SHA-256 value printed after `PLAN`. Any snapshot change invalidates it.
Run `plan` again after applying; successful completion should require no operations.
When you have finished and `token-cache` is configured, run `logout`. It attempts to
revoke the token and removes the cache; `REVOKE_FAILED` means that the token may
remain valid until it expires.

```sh
./gmail-filters logout
```

For routine additions, run `apply` without `--confirm` instead of the two runs. It
prints the same counts and codes, writes the report, and then asks
`APPLY operations=N? [y/N]` on the controlling terminal (`/dev/tty`); only `y` or
`yes` (case-insensitive) applies that same snapshot, and any other answer or EOF prints `CANCELLED`
without writes. Input typed before the prompt is discarded. The report already exists
when the prompt appears, so it can be read from another terminal before answering.
The prompt appears only for a `PLANNED` candidate without `DUPLICATE`, `CONFLICT`,
`AMBIGUOUS_LABEL`, `UNSUPPORTED_FILTER`, or `INVALID_VALUE` decisions; recovery and
those cases still print `PLAN_CHANGED` and require `--confirm`. When the prompt
would be offered but there are no operations, it prints the candidate status without
asking. Only one complete answer line of at most 256 bytes counts; a longer line or
EOF without a newline cancels. When standard output is not a terminal
or `/dev/tty` cannot be used, it stops with `CONFIRM_REQUIRED`. Do not run it as a
background job: reading the terminal stops it.
Reports, backups, journals, and locks stay in the private working directory.

Do not edit filters or labels in Gmail, another device, or another tool during
apply or while a journal exists. The sole exception is deleting extra filters
reported by the tool. Do not run two instances in the same directory. A fixed
`gmail-filters.lock` uses flock; process exit releases it without manual deletion.
Both commands use the fixed `gmail-filters-journal.json` path.

An uncertain creation leaves a journal. Run plan to obtain recovery operations;
only `apply --confirm` can perform them. Recovery may delete the old filter, clear
the journal, or discard the journal without Gmail writes after external changes.
Recovery then compares every Gmail filter with the state expected for that
operation: unchanged since planning when only the journal is cleared or discarded,
or without exactly the old filter after a deletion. Any other state reports
MISMATCH and keeps the journal; run plan again.
The private report retains the original contents for manual repair. WAIT_RETRY
requires waiting at least 600 seconds after an unidentified creation request.
This interval is adjustable in `sync_engine.RETRY_SECONDS` and is not empirically
validated.

NORMALIZED_BY_GMAIL means the saved contents differ from the request. Delete the
reported new filter in Gmail and run plan again. UNKNOWN_CREATION reports IDs
created since the request: inspect them and delete only those with the planned
labels and actions. DUPLICATE reports equal or additive OR overlaps; delete the
extra old filter in Gmail before continuing. Nearby filters prevent journal
discard. External edits may require manual repair using the private backup.

A creation can finish after the waiting interval, leaving a duplicate containing
the original conditions. A later plan normally detects it. If the response was
lost, the journal cleared, and Gmail rewrote the delayed creation, detection may
instead report AMBIGUOUS_LABEL when another address is added. This accepted
limitation preserves original routing but cannot guarantee exactly one filter.
Deletion rechecks both filters, but the API has no conditional delete: concurrent
edits after those checks cannot be prevented. Real Gmail normalization, callback
behavior in WSL, and delayed completion timing require user verification.

Exit codes: 0 success; 1 requires confirmation or recovery, or the prompt was declined;
2 input, authorization, transport, or internal failure, including `CONFIRM_REQUIRED`
when terminal confirmation is unavailable. Public output contains only codes, counts,
confirmation values, filter IDs, generated report names, and the authorization URL. All other details go
to owner-only report files. `add_label_fields.py` retains XML input for optional
Bitwarden field maintenance; the XML update and verify commands are removed.

## Access-token cache

The settings template sets `token-cache = "token-cache.json"`, a file in the working
directory. An existing settings file needs this line added by hand. You can also use
`--token-cache /private/linux/path/token.json` with `plan` or `apply`.
Without either, nothing is cached. A configured cache automatically applies to every
run. Pass `--token-cache ''` to disable caching for one `plan` or `apply`. With
caching enabled, exit leaves the saved access token valid.
Keep the plaintext cache outside the repository. Its parent must be owned by you,
not writable by group/others, and on supported Linux storage outside `/mnt/c`.
Existing files must be private regular files; links and tool/client collisions
are refused. In the working directory, cache names starting with `.`,
`gmail-filters-backup-` or `gmail-filters-journal-` are rejected with
`UNSAFE_TOKEN_CACHE`; use a plain name such as `token-cache.json`.
Only the access token, UTC expiry, client ID and actual granted
scopes are saved. Refresh tokens, authorization codes and addresses are never saved.
Reuse requires matching client, sufficient scopes and ten minutes of remaining
validity; otherwise authorization replaces the cache. This margin does not
ensure that a long apply finishes before expiry.

A leaked token permits filter and label changes until expiry (about one hour).
After finishing, run `logout`. It uses the settings file's cache path; pass
`--token-cache /private/linux/path/token.json` for another cache, which bypasses the
settings file. Logout requires no stdin, domain, client JSON, report, lock or journal.
It attempts revocation then removes the validated cache. Failed revocation leaves
the token valid until expiry even after local deletion. Logout can interrupt an
apply in another directory using the same token; its journal remains for recovery.
HTTP 401 and refresh failures stop without retries or reauthorization, preserving
journals. A 401 removes only the cache inode used by this invocation; replaced
files remain. Run plan to recover.

If an existing cache in the working directory is named `gmail-filters.toml`,
move it to a fresh private path such as `/private/linux/path/token.json`, keeping
mode 600. Run `logout --token-cache` with the new path to revoke and remove it,
or point `token-cache` at the relocated file to keep using it. The old name is
reserved for settings, and hard links to that entry are refused as caches.

Cache exit codes: 0 for `LOGGED_OUT`, `NO_TOKEN_CACHE` and `REVOKE_FAILED`
after successful local deletion; 2 for `UNSAFE_TOKEN_CACHE`, `INVALID_TOKEN_CACHE`,
`TOKEN_REJECTED`, `TOKEN_EXPIRED`, `TOKEN_CACHE_WRITE_FAILED` and
`TOKEN_CACHE_NOT_REMOVED`. A removal warning accompanying `TOKEN_REJECTED`
does not change its exit code.

## Generic OAuth setup

Create a Google Cloud project and enable the Gmail API. Configure the OAuth consent
screen as External in testing and add yourself as a test user. Create a Desktop app
OAuth client and download its JSON into the private WSL working directory, then run
`chmod 600 client.json` (using your downloaded filename). WSL requires `uv`; the
first run downloads the pinned packages. Test-mode refresh-token expiry is
irrelevant here because refresh tokens are never saved or used.

Because the app stays in testing, Google may show a warning that it has not
verified the app. Continue only when the page shows the app name and the account
you configured yourself and you opened the URL printed by this tool: choose the
advanced or continue option, then grant both requested permissions. Otherwise
close the page. If a permission is left unchecked, the tool attempts to revoke
the token it received and stops with `AUTHORIZATION_FAILED`; nothing is saved.
If that revocation fails, the unsaved token expires in about one hour. You can
also remove the app's access in your Google Account settings.

## gmail-label の書き方

This format is shared by `sync_filters.py` and the optional `add_label_fields.py`
maintenance workflow. Only active personal login items are eligible; organization,
deleted and archived items are excluded. Address sources are the login username
and non-label Text field values, restricted to the selected domain.

Use Text custom fields named `gmail-label`. Field names ignore surrounding
whitespace and case. Multiple fields may supply multiple values. An empty value
is unset; `-` excludes the address from synchronization. Create new items from a
template containing an empty Text field. Maintenance adds that empty field; it
skips items that already have a field of this name, regardless of field type,
and does not interpret its value as a synchronization instruction.

Write `ラベル | 条件`, for example `Sample | subject:Ticket`: the added branch
matches that recipient AND the supplied condition. Without a condition, the
added branch matches all mail to that recipient. Existing filter conditions and
old recipients remain. The first literal ` | ` separates label and condition.
Empty label/condition components, control characters, unbalanced brackets or
quotes, and labels over 225 characters are invalid (`INVALID_VALUE`). A malformed
value invalidates that item's specifications; other valid items remain independent.

Before API planning, each specification's label is resolved case-insensitively
against existing user labels. A unique match supplies the canonical Gmail name
for filter selection as well as label lookup; multiple matches block that label
with `AMBIGUOUS_LABEL` (decision exit 1). Unmatched names remain new-label names.
Distinct unmatched label spellings that are equal under `casefold()` (such as
`Foo` and `foo`) anywhere in the input are also blocked with `AMBIGUOUS_LABEL`;
no label or filter is created for that name, while unrelated targets remain
available. Repeated identical spellings are not ambiguous.
Addresses are compared in lowercase. Label-field maintenance uses the shared
field-name rules above and does not select synchronization targets by label value.

A local part beginning with `-` is not accepted as an address. If an item has a
valid assigned label but no accepted address in the selected domain, it reports
`NO_ADDRESS`; invalid specifications still report `INVALID_VALUE` first.
An existing filter's exclusion of that recipient, an unsafe rewrite, or a newly
introduced collision between positive and negative recipients causes
`UNSUPPORTED_FILTER`. Existing unrelated contradictions do not alone block an addition.

Specifications for a shared address are aggregated before planning. Empty values
are ignored when concrete values exist. Combining exclusion with a label, or the
same label both with and without a condition, reports `CONFLICT` and makes no
addition for that address. Different labels are independent; different conditions
for the same label are retained as separate OR branches. Empty-only specifications
may report `UNSET`, `REFERENCED` or `DONE` depending on existing recipient matches.
`DONE` with a condition does not verify the condition itself.

API-specific safeguards overlay full-input aggregation: forwarding filters and filters
that cannot be represented block specifications for their known user labels with
`UNSUPPORTED_FILTER` (label blocking ignores case). Equal or additive-overlapping
filters report `DUPLICATE` and block their labels; unsupported/forwarding blocking
keeps `UNSUPPORTED_FILTER` when both reasons apply. Unrelated labels can still
have operations, but `DUPLICATE` remains exit 1. Where multiple existing same-label
filters cannot be narrowed to one target, planning reports `AMBIGUOUS_LABEL`.

See the complete [API-tool code reference](#api-tool-code-reference) for codes,
exit handling and recovery actions. Label-field maintenance has its own table below.

## API-tool code reference

This table covers `sync_filters.py` plan/apply and settings errors shared with logout,
including reachable helper errors, planner decisions, recovery results, and output markers. `INVALID_QUERY` is included
as an internal, remapped code so the source inventory stays conservative. The XML-only
`read_bounded` helper and XML parser diagnostics are outside this API path.

Exit codes below follow `main()`: caught InputError is 2 except MISMATCH,
NORMALIZED_BY_GMAIL, UNKNOWN_CREATION and ACCOUNT_CHANGED (1); interruption and
unexpected exceptions are 2. Plan returns 1 for a journal, non-PLANNED status or
failure decisions. Apply also requires candidate PLANNED/RECOVERY and result
APPLIED/RECOVERED/PLANNED for exit 0. An EXTERNAL_CHANGE discard can print RECOVERED
but still exit 1. A DUPLICATE candidate can print APPLIED but still exit 1.

`*` means the line itself does not determine the final exit: decisions/statuses
are combined, and apply can subsequently fail with exit 1 or 2. Thus `0/1*` describes
the normal combined decision path; a later runtime error takes precedence. Markers
and browser messages can accompany any final exit. “Existing only” means this code
does not itself create a journal; one recorded earlier in this or a previous run
may still exist. For plan, no new journal is written; any journal is pre-existing.
“May remain” includes failures after a pending creation was recorded. Never remove
an existing journal merely to retry; inspect the report/backup and use recovery.
No journal at exit does not prove that no API mutation happened (for example label
creation or a failure after a completed operation).

| Code | Meaning | Where | Exit | Journal | Safe next action |
| --- | --- | --- | --- | --- | --- |
| `PLANNED` | Plan constructed; apply also prints this before execution, and as its result when no operations remain. | Both | 0/1* | Existing only | Inspect counts or report; apply with the matching PLAN value or answer the terminal prompt. |
| `RECOVERY` | Pending journal has a safe recovery operation. | Both | Plan 1; apply 0/1* | Yes until recovery completes | Inspect recovery report, then run apply with `--confirm` (no terminal prompt); do not remove the journal manually. |
| `RECOVERED` | Recovery operation completed, all filters matched its expected state, and journal cleared. | Apply | 0 for RECOVERY candidate; 1 for EXTERNAL_CHANGE candidate* | No at this point | Inspect report and original backup; plan again with a fresh report. |
| `APPLIED` | Operations completed and final filter multiset matched. | Apply | 0 for PLANNED candidate; 1 for DUPLICATE candidate or failed decisions* | No at this point | Inspect result, then plan again; resolve any remaining failure decisions. |
| `PLAN_CHANGED` | Confirmation differs from current snapshot, or is missing where the terminal prompt is not offered; no operations applied. | Apply | 1 | Existing only | Run plan with a fresh report; inspect and use its full confirmation value. |
| `CANCELLED` | The terminal prompt received an answer other than `y`/`yes`, or EOF; no backup, journal or Gmail write. | Apply | 1 | Existing only | Rerun apply when ready, or use plan and `--confirm`. |
| `CONFIRM_REQUIRED` | Apply without `--confirm` needs a prompt, but standard output is not a terminal or `/dev/tty` is unusable; nothing applied. | Apply | 2 | Existing only | Run in an interactive terminal without redirecting output, or use plan and `--confirm`. |
| `DUPLICATE` | Equal or additive-overlapping filters, or multiple recovery matches. | Both | 1* | May remain | Inspect reported IDs and report; delete only confirmed extra filters, then plan again. |
| `EXTERNAL_CHANGE` | Old filter changed, nearby replacement found, or original disappeared. | Both | 1* | Yes; discard operation may clear it on apply | Stop writes; compare backup/report with Gmail. Confirm only the proposed recovery/discard, then plan again. |
| `WAIT_RETRY` | Creation outcome unknown and retry interval has not elapsed. | Both | 1* | Yes | Do not retry creation; wait until 600 seconds after request, then plan again. |
| `UNKNOWN_CREATION` | Unexpected new filter IDs or creation returned no usable ID. | Both | 1* | Yes | Inspect reported IDs and report; remove only confirmed extra filters, then plan recovery. |
| `NORMALIZED_BY_GMAIL` | Returned or saved filter differs from expected contents. | Both | 1* | Yes | Inspect report and IDs; delete the reported new filter after confirming its identity, then plan recovery. |
| `MISMATCH` | Required filter changed/disappeared, label creation was not uniquely verified, or the final filters differ from the expected state (including recovery). | Apply | 1 | May remain | Stop; inspect backup/report and journal. Plan recovery before further writes. |
| `ACCOUNT_CHANGED` | Authorized primary address differs from journal account. | Both | 1 | Yes | Stop; use the original account for journal recovery. Do not discard it to bypass the check. |
| `ACCOUNT_UNCONFIRMED` | Exactly one primary send-as identity could not be established. | Both | 2 | Existing only | Check the intended account's primary identity; stop until it is unambiguous. |
| `ADDED` | Recipient addition to an existing filter planned. | Both | 0/1* | Existing only | Inspect before/after contents before confirming apply. |
| `NEW_LABEL` | A new filter is planned; an API label may be reused or created. | Both | 0/1* | Existing only | Inspect label and conditions before confirming apply. |
| `DONE` | Recipient registered; a supplied condition is not verified. | Both | 0/1* | Existing only | Check the condition manually if supplied. |
| `EXCLUDED` | Specification excludes the address from synchronization. | Both | 0/1* | Existing only | Check that exclusion is intended; no addition for that address. |
| `UNSET` | No concrete specification or registration. | Both | 0/1* | Existing only | Add a specification if needed, synchronize Bitwarden, then plan again. |
| `REFERENCED` | Address mentioned without recipient registration. | Both | 0/1* | Existing only | Inspect the existing filter and decide whether a specification is needed. |
| `CONFLICT` | Contradictory shared-address specifications. | Both | 1* | Existing only | Reconcile exclusion/label or conditional/unconditional conflict, sync Bitwarden and replan. |
| `AMBIGUOUS_LABEL` | Planner cannot select one filter, API label lookup has multiple case-insensitive matches, or unmatched input label spellings differ only under casefolding. | Both | Decision 1*; raised lookup error 2 | Existing only | Inspect filters/labels; make the target unique before replanning. |
| `UNSUPPORTED_FILTER` | Unsafe conditions, forwarding or unrepresentable filter blocks a label. | Both | Decision 1*; escaping InputError 2 | Existing only | Inspect the affected label/filter manually; do not bypass the safety check. |
| `INVALID_VALUE` | Malformed label/condition specification. | Both | Decision 1*; escaping InputError 2 | Existing only | Correct the specified item, sync Bitwarden, then plan again. |
| `NO_ADDRESS` | Assigned item has no accepted address in the chosen domain. | Both | 1* | Existing only | Check its username/Text addresses and domain, sync Bitwarden, then replan. |
| `INVALID_QUERY` | Internal query parser refusal; normally remapped to INVALID_VALUE, UNSUPPORTED_FILTER or SELF_CHECK_FAILED. | Both (internal) | Mapped 1/2; escaping InputError 2 | Existing only | Correct malformed specifications or inspect unsupported filter conditions; report unexpected direct emission. |
| `SELF_CHECK_FAILED` | Independent planner/conversion verification failed before operations. | Both | 2 | Existing only | Stop and report the code; do not apply this candidate. |
| `LIMIT_EXCEEDED` | Capacity including temporary replacement would exceed 1000 filters; operations suppressed. | Both | 1* | No new journal | Reconsider filter layout; plan again before applying. |
| `INVALID_ARGUMENTS` | CLI arguments were invalid or a required value was absent from both arguments and settings. | Both, logout | 2 | Existing only | Correct command/options without posting private arguments. |
| `STDIN_OPTION_REQUIRED` | A pipe or file is supplied without `--stdin`. | Both | 2 | Existing only | Add `--stdin` for item-list JSON. Redirect stdin from `/dev/null` for the built-in Bitwarden read without a terminal. |
| `UNSAFE_SETTINGS` | The settings entry could not be read as an owner-only regular file. | Both, logout | 2 | Existing only | Use a regular file you own with mode 600. |
| `INVALID_SETTINGS` | Settings exceed 64 KiB or contain invalid UTF-8, TOML, keys or values. | Both, logout | 2 | Existing only | Check the file privately against the template. |
| `BW_SYNC` | Built-in Bitwarden synchronization is starting. | Both | Progress | Existing only | Wait for the result. |
| `BW_LIST` | Built-in Bitwarden item listing is starting. | Both | Progress | Existing only | Wait for the result. |
| `BW_NOT_FOUND` | Bitwarden CLI executable was missing. | Both | 2 | Existing only | Make `bw` available on the command path. |
| `BW_SYNC_FAILED` | Bitwarden synchronization failed. | Both | 2 | Existing only | Check the unlocked Bitwarden session privately and retry. |
| `BW_LIST_FAILED` | Bitwarden item listing failed. | Both | 2 | Existing only | Check the unlocked Bitwarden session privately and retry. |
| `BW_TIMEOUT` | A Bitwarden command exceeded its post-launch time limit. Reported after cleanup. | Both | 2 | Existing only | Check Bitwarden connectivity and retry. |
| `REPORT` | The automatically named report was published. | Both | Marker | Existing only | Read the report at the printed filename. |
| `INVALID_DOMAIN` | Domain is not a valid bounded ASCII domain. | Both | 2 | Existing only | Correct `--domain` or `domain` in the settings file and replan. |
| `INVALID_VAULT` | Bitwarden output or JSON supplied with `--stdin` is not a vault item list. | Both | 2 | Existing only | Check the built-in Bitwarden listing or supply item-list JSON with `--stdin`. |
| `INVALID_ITEM` | An item is not an object or lacks a valid name. | Both | 2 | Existing only | Check the item in Bitwarden or the JSON supplied with `--stdin` privately. |
| `INVALID_FIELDS` | Custom-field list/name/Text value has an invalid structure. | Both | 2 | Existing only | Correct the field in Bitwarden or the JSON supplied with `--stdin`. |
| `INVALID_LOGIN` | Login object or username has an invalid structure. | Both | 2 | Existing only | Correct the login in Bitwarden or the JSON supplied with `--stdin` and replan. |
| `DUPLICATE_JSON_KEY` | JSON object repeats a key. | Both | 2 | May remain | Check Bitwarden output, stdin, client JSON or journal privately. Preserve any existing journal for recovery. |
| `NONFINITE_JSON_NUMBER` | JSON contains NaN, Infinity or overflowing numeric value. | Both | 2 | May remain | Check Bitwarden output, stdin, client JSON or journal for nonfinite values. Preserve any existing journal. |
| `JSON_TOO_DEEP` | JSON nesting exceeds the input limit. | Both | 2 | May remain | Check Bitwarden output, stdin, client JSON or journal for deep nesting. Preserve any existing journal. |
| `INVALID_JSON` | Malformed/non-UTF-8 JSON or invalid JSON input type. | Both | 2 | May remain | Check Bitwarden output, stdin, client JSON or journal privately. Preserve any existing journal. |
| `INPUT_TOO_LARGE` | Bitwarden item output, stdin or journal input exceeds its size limit. | Both | 2 | May remain | Check the private input size/source; preserve any oversized journal for investigation. |
| `INPUT_UNREADABLE` | Stream input could not be read. | Both | 2 | May remain | Fix the input stream; preserve any existing journal and plan again. |
| `INVALID_OUTPUT_PATH` | Report path is not a permitted filename, conflicts with fixed paths, or publication destination invalid. | Both | 2 | May remain | Use a fresh report basename in the private working directory; preserve journal files. |
| `OUTPUT_EXISTS` | Report, backup or temporary journal publication name already exists. | Both | 2 | May remain | Preserve existing files; use a fresh report name. Investigate a journal/backup collision before further writes. |
| `OUTPUT_FAILED` | Private file publication failed; some earlier API operations may already have completed on apply. | Both | 2 | May remain | Stop; inspect backups and journal durability. Resolve storage failure, then plan recovery; never assume no API write occurred. |
| `UNSAFE_OUTPUT_DIRECTORY` | Publication parent ownership, permissions or accessibility failed. | Both | 2 | May remain | Use an owner-controlled private Linux directory; preserve pending journal and backups. |
| `UNSUPPORTED_FILESYSTEM` | Directory filesystem not allowed or could not be established. | Both, logout settings | 2 | Existing only | Use supported Linux ext4/xfs/tmpfs/overlay storage; keep journal and backups together. |
| `UNSUPPORTED_PLATFORM` | Runtime is not Linux. | Both, logout | 2 | Existing only | Run in Linux/WSL, using the intended private working directory. |
| `UNSAFE_WORK_DIRECTORY` | Working directory could not be opened or failed its ownership or mode check. | Both, logout settings | 2 | Existing only | Verify directory ownership and chmod 700; preserve its journal. |
| `UNSAFE_LOCK` | Lock is not a private regular file owned by the user. | Both | 2 | Existing only | Stop; investigate ownership/type without bypassing a running instance. |
| `LOCKED` | Another instance holds the working-directory lock. | Both | 2 | Existing only | Wait for it to finish; do not delete the lock to bypass it. |
| `UNSAFE_JOURNAL` | Journal is not a private regular file owned by the user. | Both | 2 | Yes | Stop; preserve the journal and investigate its origin/permissions before recovery. |
| `CLIENT_NOT_FOUND` | The client path from `--client-secret` or `client-secret` in the settings file does not exist. Relative paths use the working directory. | Both | 2 | Existing only | Run from the private working directory or correct the path to the Desktop client JSON. |
| `UNSAFE_CLIENT` | OAuth JSON is not private/owned/regular, it or its directory cannot be opened, or it is under /mnt/c. | Both | 2 | Existing only | Use the intended Desktop client JSON, mode 600, in private Linux storage. |
| `INVALID_CLIENT` | OAuth JSON is not a desktop-client object or lacks required fields or expected Google endpoints. | Both | 2 | Existing only | Obtain the correct Desktop app client JSON; do not edit endpoints to bypass validation. |
| `AUTHORIZATION_FAILED` | OAuth flow/session setup failed, or a requested permission was not granted. | Both | 2 | Existing only | Check the configured client/test user and retry authorization only when ready; preserve pending journal. |
| `AUTHORIZATION_COMPLETE` | Browser callback success-page message; not proof that operations completed. | Both (browser) | 0/1/2* | May remain | Return to terminal and inspect its final status/exit before deciding next steps. |
| `UNSAFE_TOKEN_CACHE` | Cache path, ownership, permissions, filesystem or collision checks failed; no authorization or cache change occurs. | Cache | 2 | Existing only | Use a supported Linux location, a permitted name and private owned file; resolve collisions before retrying. |
| `INVALID_TOKEN_CACHE` | Cache JSON, size or exact access-token schema is invalid; the file is left intact. | Cache | 2 | Existing only | Inspect the cache privately; preserve it for investigation and choose a new safe cache path to authorize again. |
| `TOKEN_REJECTED` | Gmail returned HTTP 401; processing stops without retry and removal of the invocation-owned cache is attempted. | Both | 2 | May remain | Preserve backup/journal and recover with `plan`; reauthorization occurs if the cache was removed. Use `logout` if it remains. |
| `TOKEN_EXPIRED` | Credential refresh failed; processing stops without retry or reauthorization. | Both | 2 | May remain | Preserve backup/journal and recover with `plan`; an expired or near-expiry cache requires fresh authorization. |
| `TOKEN_CACHE_WRITE_FAILED` | Saving the new access token failed; its revocation is attempted and processing stops. | Cache | 2 | Existing only | Resolve storage or permission failures before retrying; a complete replacement cache may already exist if directory fsync failed. |
| `TOKEN_CACHE_NOT_REMOVED` | Cache deletion or directory fsync failed, or another invocation replaced the cache; logout does not report LOGGED_OUT. | Cache | 2 | May remain | Inspect the cache privately and retry `logout`; when accompanying TOKEN_REJECTED, preserve the journal and recover with `plan`. |
| `LOGGED_OUT` | Validated cache was removed after a revocation attempt. | Cache | 0 | Existing only | No further cache cleanup is needed; check for REVOKE_FAILED before assuming the token was revoked. |
| `NO_TOKEN_CACHE` | No cache file exists at the validated location. | Cache | 0 | Existing only | No local cache cleanup is needed; this does not prove previously issued tokens were revoked. |
| `REVOKE_FAILED` | Logout removed the local cache, but token revocation failed; the token may remain valid until expiry. | Cache | 0 | Existing only | Treat any retained copy as usable until expiry, up to about one hour; local deletion alone does not revoke it. |
| `API_ERROR` | HTTP/transport/response parsing failed; apply may have an uncertain mutation. | Both | 2 | May remain | Stop; preserve backup/journal. Plan recovery before retrying mutations. |
| `INTERRUPTED` | Ctrl-C (SIGINT), or SIGTERM or non-ignored SIGHUP during Bitwarden. Bitwarden interruptions are reported after cleanup. | Both | 2 | May remain | Inspect the journal and backup if present, then plan recovery. |
| `INTERNAL_ERROR` | Unexpected exception was redacted. | Both | 2 | May remain | Stop; report the code without private values; inspect journal/backup and plan recovery before writes. |
| `FILTER_ID` | Associated filter identifier, printed with a status or error. | Both | 0/1/2* | May remain | Use the ID with the private report to identify the filter; do not delete blindly. |
| `PLAN` | Full snapshot confirmation hash; printed before the apply prompt or result. | Both | 0/1/2* | May remain | Retain privately; confirm only the reviewed snapshot. Replan after changes. |

## Bitwarden label-field maintenance (`add_label_fields.py`)

This separate, optional tool appends an empty Text `gmail-label` field to eligible
personal login items. It reads a Gmail XML export and uses the unlocked Bitwarden
CLI; it does not require OAuth or write Gmail filters. Run it on Linux/WSL with
Python 3.12 or newer. Keep real data and backups outside the repository.
Use the shared [gmail-label format](#gmail-label-の書き方) for the fields maintained here.

作業はリポジトリの外にある、所有者だけがアクセスできるディレクトリで行います。
Linux の ext4・xfs・tmpfs・overlay を使い、`/mnt/c` 以下には置かないでください。
journal にも出力と同じ条件が必要です。実データ・出力をコミットしないでください。
新しいターミナルを開くたび、以下の `SCRIPT_PATH` の設定、`umask 077`、`cd` を実行します。
最初のパスは実際のチェックアウトに合わせてください。`mkdir` は初回だけ実行します。

```sh
SCRIPT_PATH=~/.dotfiles/tools/gmail-filters
umask 077
mkdir -m 700 "$HOME/gmail-filter-work"  # 初回だけ
cd "$HOME/gmail-filter-work"
```

### 一度だけ行う空フィールドの追加

1. パスワード保護付きの暗号化エクスポートで Bitwarden をバックアップします。
   添付ファイルは含まれません。
2. 実行中は他の端末・ブラウザ拡張を含め Bitwarden を編集しない状態にします。
   並行変更は上書きされる可能性があり、書き込み後の比較でも検出を保証できません。
   CLI 2026.11.2 では「ページ読み込み時の自動入力」が失われます。CLI では読めず検出できません。
   パスワードが前後とも未設定のログインでは、passwordRevisionDate の記録だけが null または
   省略へ変わることがあります。この既知の差分だけを許容し、パスワード自体の消失は許容しません。
3. Gmail の全フィルタを今エクスポートし、作業ディレクトリの `mailFilters-01.xml` に保存します。
   ロック解除済み CLI で、表示だけの実行の直前に `bw sync` を成功させます。
   同期が失敗したら止めてください。毎回の preview と `--apply` の直前に必須です。

```sh
bw sync &&
python3 "$SCRIPT_PATH/add_label_fields.py" --domain example.com --filters mailFilters-01.xml
```

4. UNSAFE_ITEM は、非空名の Hidden フィールドで、非空値が同名の最初の Hidden 値と違う項目です。
   最初が空文字列・null で次が非空値でも対象です。逆に最初が非空で次が空なら安全です。
   Text フィールドや名前のない Hidden フィールドはこの判定の対象外です。
   CLI が不正なパスワード履歴を足すため書き込みません。その ID の項目にはアプリで手動追加します。
   unsafe 件数は通常のスキップと別で、limit を消費しません。
5. まず1件だけ実行します。journal は以後も必ず同じ `pending-item.txt` を使います。

```sh
bw sync &&
python3 "$SCRIPT_PATH/add_label_fields.py" --domain example.com --filters mailFilters-01.xml \
  --apply --limit 1 --journal pending-item.txt
```

6. 画面で空 Text フィールドが残り、他の値が変わらないことを確認します。
   その後 limit を残りの件数へ変えて実行します。最初の成功は全項目の形を保証せず、後で安全に
   停止することがあります。停止時は下の復旧手順に従います。
   アプリで確認・修正した後も、再開する preview／apply の直前に `bw sync` を成功させます。

端末の stderr では一覧読み取り中に活動表示、apply 中に処理済み／総数を1行で表示します。
総数は limit と対象件数の小さい方、処理済みは追加と通常スキップの合計です。
ファイルやパイプへ stderr を送る場合は進捗を出しません。表示失敗は処理結果に影響しません。

既存フィルタに宛先登録済みの項目は対象外です。参照だけの項目、対象ドメインのアドレスが
まだない項目も対象です。書き込み直前にも条件を確認します。

### 一括追加の停止と復旧

一括追加が止まっても journal がなければ、未確認の書き込みはありません。
ロック中・出力ディレクトリ不許可など原因を直し、直前の `bw sync` 成功後に再実行します。
journal がある場合だけ、表示された ID の項目をアプリで確認し、必要ならその項目だけ直します。
その後、次のコマンドで記録を消します。アプリ側の確認・修正後はキャッシュが古い可能性が
あるため、再開する preview／apply の直前に必ず `bw sync` を成功させてください。
同期が失敗したら再開せず止めます。自動復旧はしません。
VERIFY_FAILED の1行目はコードと ID、その後の DIFF 行は値を含まないスキーマパスです。
最大10件を安定した順序で表示します。既知のスキーマキーだけを表示し、未知のキーや
ASCII 識別子でないキーは `?` で示します。
項目名・カスタムフィールド名・値は表示しません。journal は確認が済むまで残ります。
バックアップ全体の取り込みは重複になる可能性があります。

```sh
python3 "$SCRIPT_PATH/add_label_fields.py" --journal pending-item.txt --confirm-item 項目ID
```

### 一括追加の終了コードと結果コード

終了コード0は成功、1は確認を要する結果、2は入力・出力・CLI・内部エラーです。
UNSAFE_ITEM は通常のスキップとは別に数え、limit を消費しません。

| コード | 意味と次の操作 |
| --- | --- |
| TARGETS / APPLIED | 対象数／追加数・skipped・unsafe を確認する |
| UNSAFE_ITEM | Hidden 重複項目はスキップ。他は継続するが終了コード1。アプリで手動追加する |
| UNVERIFIED_ITEM | journal が残る。アプリ確認後に確認解除する。終了コード1 |
| CONFIRMED | journal 解除済み。再開直前に bw sync を成功させる。失敗なら停止 |
| BW_FAILED_数値 | journal の有無に応じて復旧し、再開直前に bw sync。失敗なら停止 |
| INTERRUPTED / INTERNAL_ERROR / VERIFY_FAILED | journal の有無に応じて復旧し、再開直前に bw sync。失敗なら停止 |
| その他の入力・出力エラー | XML・JSON・引数・保存先の条件を確認する。内容を端末へ貼らない |

## Unconfirmed behavior

Gmail condition-length limits and persistence of empty Text fields require real
service verification. API normalization, WSL callback behavior and delayed
completion timing also remain unconfirmed, as described above.

## Development

Use synthetic data only. With `SCRIPT_PATH` set to the directory of these tools, run:

```sh
cd "$SCRIPT_PATH"
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s . -p 'test_*.py'
```

Linux-specific permissions and subprocess tests must also be checked on Linux.
