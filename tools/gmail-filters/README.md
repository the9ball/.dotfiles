# Gmail filters

Manage explicit, human-reviewed address-to-existing-label filters for one
personal Gmail account. Do not run online commands from an agent workspace.
This is not an email client, vault integration, addy.io integration or filter
importer. All examples and tests here use synthetic data.

## Isolation and setup

Use Python 3.11+ on Linux with a private local disk filesystem supporting owner
modes, flock, SQLite locking and fsync. The tool refuses state and backup
directories unless /proc/self/mountinfo reports ext4, ext3, xfs, btrfs, f2fs
or zfs, and refuses platforms where it cannot determine the filesystem
(including macOS and Windows). Every ancestor of those directories must be
owned by root or you and not writable by others (a root-owned sticky directory
such as /tmp is accepted). NFS, overlay, FUSE, tmpfs and synced/shared
directories are not supported. Never share one managed Gmail account across
OS users or machines running this tool. Keep the vault export and OAuth client under a
separate OS account or isolated environment with neither mounted to the agent.
A folder name, ignore rule or convention alone does not prevent reads by the
same OS user. Do not use the repository for personal data. Run commands with
umask 077 and create dedicated mode-0700 data and backup directories. Inputs
must be regular files; input/output path traversal refuses symlink parents,
and private outputs require an owned non-symlink directory.
Never synchronize snapshots, state or backups to undeclared destinations.

Offline commands use the standard library. For personally run online commands,
create an isolated venv and install the requirements; create Google's OAuth
Desktop app credentials and store the JSON owner-only, outside the project.
Expect a local loopback consent screen. The CLI uses short-lived in-memory
bearers only; it opens a new login per online invocation and never persists or
uses refresh tokens. Google's External / Testing setting generally expires
refresh tokens after seven days for this scope set; personal-use verification
exceptions do not imply indefinite credentials or warning-free access. Request
only Gmail settings.basic and labels plus OpenID email identity. The labels
scope permits updates at Google, but this tool implements only labels.list.
Allow the operator to read the requested grants and choose the exact Gmail
account. Do not assume Workspace aliases, non-Gmail accounts or Google group
addresses are supported.

## Extract and reconcile

    python gmail_filters.py extract --vault /private/export.json --vault-id <uuid> --domain example.test --output /private/scan.json
    python gmail_filters.py reconcile --scan /private/scan.json --rules /private/rules.json --output /private/reconciliation.json

Keep a caller-chosen random UUID for each export lineage; a vault migration or
restore may break item continuity. Input is Bitwarden individual unencrypted
JSON, login username and type-0 Text custom fields only. Whitespace, comma,
semicolon and angle brackets split complete ASCII dot-atom address tokens.
Quoted/commented/escaped forms are unsupported and get fixed reason codes when
recognized as address-like. Domain-only normalization and exact match by
default; --include-subdomains includes proper subdomains. Name matching is not
required for Text extraction. Addresses in other field types, names, notes,
URI values or unsupported schemas may be absent. Missing/duplicate item UUIDs
do not establish continuity. A secret that itself looks like an address in a
Text field can still appear: inspect the derived file before passing it on.
--proposed-rules can describe proposed label changes without altering confirmed
rules. Renames, disappearance or reorder never update confirmed rules.

## Confirm and plan

A confirmed rules file is an explicit JSON array, not the extracted scan.
Example row (all values fictitious):

    {
      "vault_id": "aa3db25c-1027-42d3-acd9-8d9242b0a314",
      "item_id": "0a3db25c-1027-42d3-acd9-8d9242b0a314",
      "address": "alias@example.test",
      "label": "Receipts",
      "sources": ["username"],
      "attestation": {
        "sub": "sample-subject",
        "email": "example@gmail.com",
        "condition": {"to": "alias@example.test"},
        "route": "route-v1",
        "positive": "sha256:1111111111111111111111111111111111111111111111111111111111111111",
        "negative": "sha256:2222222222222222222222222222222222222222222222222222222222222222",
        "bcc": "sha256:3333333333333333333333333333333333333333333333333333333333333333"
      }
    }

Enroll once with --first-ever only if no prior management state ever existed
for this account. The stable subject selects a single ledger and durable
enrollment marker under .gmail-filters in the current OS user home directory
(from the OS account database, not HOME). Keep the printed subject private.
Use --client, --account and --subject with other online commands. Never remove
the enrollment marker or ledger, or switch OS user/host to bypass a hold. If
either is missing after enrollment, stop; do not enroll again or assume filter
ownership. Deleting all local state or changing hosts is not mechanically
detectable. No content-based adoption is implemented.

The operator must independently check known positive, negative and BCC messages
at the individual-message level in Gmail after forwarding. Thread search,
docs and upstream address lists do not prove matches. Write one private JSON
evidence record per check, with exactly these keys and no message bodies,
headers or secrets:

    {"kind": "positive", "result": "matched", "sub": "sample-subject",
     "email": "example@gmail.com", "condition": {"to": "alias@example.test"},
     "route": "route-v1", "checked_on": "2026-12-01"}

kind is positive, negative or bcc; result must be matched, not_matched and
matched respectively. Name the file `<sha256-of-its-bytes>.json`, mode 0600,
in an owner-only (0700) directory passed as --evidence to diff, backup and
apply, and use `sha256:<that digest>` as the reference. diff, backup and apply
re-read every record before logging in and stop if one is missing, edited, or
bound to another subject, address, condition or route (including reuse of an
older route's evidence). The reviewed plan digest covers the references, so
editing a record also invalidates the approval. Also declare the current
forwarding route revision/fingerprint. The records remain your own assertions:
the tool cannot check Gmail's actual matching or the route. Revise the route when forwarding
changes and re-check conditions. Evidence is bound to exact condition, Gmail
subject and email, plus that current route. Retain obsolete rules explicitly
if the address should still be handled. Never delete a rule because a scan
stopped observing it. Editing the desired rules list is a separate explicit
decision; removing a confirmed rule proposes deleting its owned remote filter.
A rule is identified by vault, item, literal address and label, so one address
can add several labels through separate rules. Only recipient (`to`) filters
that add one existing user label are created; any other criteria or action is
refused. Moving a rule to another item with the same address and label needs
two applies (remove the old rule, then add the new one), because the new rule
would otherwise duplicate the existing filter.

    python gmail_filters.py enroll --first-ever --client /private/oauth.json --account example@gmail.com
    python gmail_filters.py diff --client /private/oauth.json --account example@gmail.com --subject sample-subject --rules /private/rules.json --route route-v1 --evidence /private/evidence --output /private/plan.json

pull writes a full snapshot; diff and apply (default or --dry-run) write a
private plan and print its digest. backup saves a verified private snapshot
bound to an exact plan without writes. Review the private plan, including
account, labels, intentional creates/deletes and route before using apply
--execute --confirm-sha256 <reviewed-digest> --backup-file /private/backups/new.json.
Replace --output with these execution flags. Apply always takes its own
exclusive new verified backup. It replans before writing and stops on any drift.
All replacements are created first and may temporarily overlap. The 1,000
filter cap includes unmanaged rules. A matching unmanaged rule is not adopted.

## Recovery

Do not run Gmail or other automation concurrently while modifying filters.
If an owned filter is changed or deleted in Gmail (including by deleting its
label), every later plan stops with MANAGED_DRIFT, even with an empty rules
list. There is no command to forget an owned filter; restore the exact filter
or treat the account as held and inspect it manually. Renaming or deleting a
label that a managed filter adds, or recreating it under the same name with a
new ID, is not handled silently: a rule naming a missing label is refused, a
recreated label is planned as an explicit replacement for review, and a filter
that Gmail changed shows as MANAGED_DRIFT. Such a replacement completes only
while the old filter is unchanged in Gmail.
A race remains possible after a snapshot or ownership check. Gmail API and
local SQLite cannot share a transaction. The private local ledger uses
SQLite DELETE journaling with synchronous=EXTRA (directory sync on commits). Do not blindly rerun on timeout. The
recover command can settle an exact previously owned delete only if its ID is
gone and the complete expected remote snapshot otherwise matches. An ID still
present, any unexpected change or another account stops without a mutation.
A write that fails before its request is handed to the HTTP sender (expired
login, failed userinfo identity check, or an unsupported request) is recorded
as not_sent: its intent and reservations are removed in one transaction, the
manifest stays unchanged and history records not_sent, so the operation can be planned again. Any failure from
the send call itself, any unexpected response, and any interrupt (including
Ctrl-C) leaves the outcome unknown and keeps the hold below.
For an ambiguous create, a matching remote filter is not proof of ownership.
The durable intent and payload/rule reservations block all further writes for
the whole account, not only the affected rule; there is no reset or abandon
command. While a hold is unresolved, only inspect with pull (diff, backup and apply refuse while an operation is
pending). Do not resume
writes for that account through a new or recreated state directory: that would
discard the reservations that prevent a duplicate of an uncertain create, and
the tool cannot detect it. A concurrent edit in Gmail during apply can also
cause a hold. Inspect Gmail manually and coordinate
recovery while preserving the journal and backup. Even after manual Gmail
cleanup, the tool will not claim any remote ID or erase uncertainty. A backup
is evidence for manual inspection and restoration, not a rollback: recreated
filters get new IDs and prior message processing cannot be undone.

## Tests

    PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -v

Uses only synthetic data, fake Gmail transport and offline CLI. No actual
Google account, OAuth flow or Gmail session is needed. Engine and CLI tests
replace the filesystem-type check in-process only (a test also confirms the
shipped module refuses an unsupported filesystem with no bypass), so they run
in any Linux temporary directory, including a container.

The tests establish synthetic acceptance only. They do not show that Google
stores a created filter exactly as sent (the tool requires an exact echo and
holds otherwise; for example, a different case in the address or label form
would hold the first real create), how long Google's tokens actually last,
how Gmail matches forwarded or BCC mail, or that a deployment host's disk
honors fsync. Check these separately, by hand, before relying on the tool.
