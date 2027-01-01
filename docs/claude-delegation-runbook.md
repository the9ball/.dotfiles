# Claude implementation delegation runbook

Deterministic gates live in `scripts/claude-delegation.py`, always copied
from trusted master. Claude only edits; postflight and Ready jobs write.
Ready is not merge approval, and the final gate stays with the user.

## Packet

Post on the target Issue (implement, or publish of an implement) or
PR (fix-review/ready/redispatch-ci, or publish of a fix-review). The
`@claude implement` prefix is reserved: any owner comment starting
with it routes to the delegation jobs (review/question jobs exclude
it), so never start an ordinary comment with that prefix. The first
line must be exactly `@claude implement`, followed by `key: value` lines:

- Identity/scope: `delegation_id` (stable per PR), `request_id` (fresh per
  request, different from `delegation_id`), `mode`, `repo`,
  `target_type`, `target_number`, `report_to` (must match the target).
- Base/branch: `base_branch: master`, `base_sha`, `branch`
  (`claude/issue-N-<slug>`), `allowed_paths` (comma-separated; workflows,
  the gate scripts, and CI execution infrastructure are always
  forbidden, even if `allowed_paths` names them: agent configuration
  the edit Action restores from the base branch (`AGENTS.md`,
  `CLAUDE.md`, `.claude/` including `.claude/settings.json`, and
  `.mcp.json`; the package step also resets these to the checkout
  state before staging, so a restoration can never be packaged as a
  delegation change), winget pin check
  (`scripts/winget-versions.sh`, its test, `winget.json`), instruction
  checks (`scripts/check-instructions.sh`, `scripts/check-files.sh`,
  `scripts/check-ci.ps1`, instruction validators/tests), gitleaks range
  (`scripts/ci-gitleaks-range.sh` and its test), Docker router build
  and regression tests (`docker-ssh/scripts/Build-DockerRouter.ps1`,
  `tests/DockerRouter/`, `tests/docker-ssh-runtime.ps1`,
  `tests/docker-ssh-bootstrap-diagnostics.ps1`,
  `tests/windows-psmux-startup-guards.ps1`,
  `tests/dotfiles-sync-winget-operation.ps1`, `tests/winget-upgrade.ps1`),
  prek hooks (`.pre-commit-config.yaml`, `tests/chezmoi-templates.py`,
  `tools/gmail-filters/test_*.py`, `tools/token-meter/test_*.py`,
  `tools/pr-watch/test_*.py`, `tools/github-dashboard/test_*.py`,
  `tools/muse-backup/test_*.py`),
  tool config files at any depth where the tool searches upward or
  per-directory (`prek.toml`, which takes precedence over
  `.pre-commit-config.yaml` and would replace the hook set;
  `.gitleaks.toml`/`.gitleaksignore`, which can allowlist secrets;
  `.shellcheckrc`, which can disable checks;
  `.github/actionlint.yaml`/`.yml`; `Directory.Build.props`/
  `Directory.Build.targets`/`Directory.Build.rsp`,
  `Directory.Packages.props`, `Directory.Solution.props`/
  `Directory.Solution.targets`, `.editorconfig`/`.globalconfig`
  (analyzer severity), `.config/dotnet-tools.json`, `global.json`,
  and `nuget.config`, which steer the dotnet build; and
  `.gitattributes`, which can install filters), shadow modules in
  every directory CI/prek puts on `sys.path` (`tools/gmail-filters`,
  `tools/token-meter`, `tools/pr-watch`, `tools/github-dashboard`,
  `tools/muse-backup`,
  `scripts`, `tests`, `link-targets/agents/tools`: any
  stdlib/startup module or package name there, including
  `unittest.py`/`sitecustomize.py`/`usercustomize.py`, plus any
  other new top-level module/package judged against the base
  tree), and aqua definitions/policy
  (`aqua.yaml`, `aqua-registry.yaml`, `aqua-policy.yaml`,
  `chezmoi/.aqua-policy.sha256`, `Dockerfile.ci`). Product modules
  imported by those tests stay editable; the test/check entry points
  CI/prek executes from the merge tree do not. Forbidden matching
  is Windows-normalized (case-insensitive, trailing dots/spaces,
  backslashes, and ADS suffixes cannot bypass it), changed and
  allowed paths must already be Windows-canonical, and a changed
  path that collides with an existing or changed path under that
  normalization (including case-only renames) HOLDs. A pin test extracts
  executed paths from `ci.yaml`, `.pre-commit-config.yaml`, and
  `scripts/check-instructions.sh` and checks their unittest discovery
  directories from the supported prek entry form, failing on detected
  unittest execution in unsupported forms or missing directory guards.
  It is a static pin, not a general shell parser or runtime sandbox.
  The pin fails if an extracted path is not forbidden,
  and mirrors every forbidden entry into the edit job's
  `disallowedTools`; adding a CI/prek entry point requires updating
  the forbidden list, the workflow, and this enumeration together.
  A delegation patch
  must not weaken the checks that validate it; change CI infrastructure
  through the normal non-delegation route instead. Binary changes are
  rejected, as is any path containing control characters (including
  newline/CR); the generated PR body JSON-encodes `changed-paths` on
  one line so a path can never inject a `Closes` or metadata line.
- Work: self-contained `task_spec` and `acceptance` (do not delegate the
  specification to the Issue/PR text), `commit_message`, `pr_title`,
  `closes_issue`, `closes_issue_number`.
- Authorization: `expires_at` (timezone required, at most 7 days ahead),
  `authorization_reference`. The packet is re-parsed (and expiry
  re-checked) in preflight, package, postflight, and ready-gate, so
  `expires_at` must cover queueing plus the edit job (60-minute
  timeout) plus postflight/Ready, with margin for one recovery
  reissue. A packet that expires mid-run HOLDs; reissue with a fresh
  `request_id` and a later `expires_at` instead of re-running.
- fix-review/ready/redispatch-ci also require `expected_head`. Ready
  also requires `review_evidence` and `review_attestation` (below).
  `mode: redispatch-ci` is the redispatch-only recovery packet: same
  `expected_head` and lifecycle fields, fresh `request_id`, and a
  self-contained `task_spec`/`acceptance` stating CI redispatch only.
  Head plus PR-body metadata must already match; preflight then
  outputs `resume=true`, the edit job is skipped, and postflight only
  refreshes the PR body and redispatches CI for the unchanged head.
  A fix-review packet whose head already matches is still an edit
  request, never a redispatch.
- Push is a separate `mode: publish` packet (see "Pre-push review"
  below). It additionally requires `source_run_id` (the staged run),
  `pre_push_review_evidence`, and `pre_push_review_attestation`.
  Issue-target publish requires `expected_head: none` and a branch
  that does not exist yet; PR-target publish requires the current
  Draft head as `expected_head`. Publish-only fields are rejected in
  every other mode.
- Closing references: the gate parses every GitHub closing-keyword
  form (close/closes/closed, fix/fixes/fixed, resolve/resolves/
  resolved; optional colon; optional `owner/repo` qualifier) in the
  existing PR body and in the packet `commit_message`. A body or
  commit message may close only the packet-authorized issue in this
  repository; any other closing reference, including one qualified
  with another repository, HOLDs.
- Lifecycle-stable fields: `base_sha` (the original implement merge
  base), `delegation_id`, `pr_title`, and `closes_issue_number` must
  not change between implement, fix-review, and ready packets for the
  same PR; the gate compares them with the existing PR body/metadata
  and HOLDs on drift. Only `request_id` is fresh per request, and
  `expected_head` advances with each pushed head.
- Size limits: the patch is at most 1,000,000 bytes and at most 100
  changed paths per package (rename/copy source and destination both
  count). The same 100-path cap also applies to the cumulative PR
  file list at redispatch-ci and Ready time, so fix cycles cannot
  grow a delegation past the cap one package at a time. Cumulative
  patch bytes across fix cycles are not capped: only each package
  is (1,000,000 bytes), because the PR files API does not reliably
  expose full patch text. Byte growth is therefore bounded by the
  per-package cap, the cumulative 100-path cap, and the orchestrator
  splitting work that outgrows reviewable size into a new delegation;
  measure cumulative size in real runs before adding a byte cap.
  Oversized packages HOLD before artifact upload/push; split the
  work into a new delegation instead of widening one packet. The
  downloaded package zip is capped per member before extract
  (patch 1,000,000, report 16,384, paths 65,536, manifest 4,096
  bytes); an over-cap member is a present-but-invalid package and
  HOLDs even with a resume head.

## Pre-push review (staged → publish)

There is no pre-push exception. An implement/fix-review run never
pushes: postflight validates the package, applies the patch on the
disposable runner, and posts a STAGED comment on the target naming
`patch-sha256`, `tree`, `source-run-id`, and the changed paths. The
local staged head SHA is not evidence (publish recreates the commit,
so its SHA differs); evidence binds the patch hash and tree.

The orchestrator then:

1. Downloads the staged run's package artifact
   (`claude-delegation-<source-run-id>`) through the GitHub API.
2. Has a reviewer who did not implement the change review the full
   patch in a fresh context. Anthropic-family review never counts:
   the implementer is Claude.
3. Posts an unedited owner comment on the same target with one
   `<!-- pre-push-review:v1 -->` block of single-token fields:
   `reviewer-model`, `reviewer-family`, `review-verdict:
   approval-equivalent`, `review-request-id`, `review-patch-sha256`,
   `review-tree`, `blockers: none`. Model/family tokens use the same
   allowlist as Ready evidence below.
4. Issues a `mode: publish` packet whose
   `pre_push_review_attestation` binds every evidence comment:

```text
owner-or-orchestrator-attribution-declaration:not-mechanical-proof;comment:<id>:<family>:<patch-sha256>:<tree>:<review-request-id>
```

Publish downloads the staged package (never this run's), recomputes
patch hash and tree, revalidates the evidence and attestation, runs
the full gitleaks scan (pinned v8.30.1 release, checksum-verified)
over the exact recreated range, and only then pushes and creates or
updates the Draft PR and dispatches CI. A gitleaks download or
checksum failure HOLDs; publish never falls back to the narrow
deterministic scan alone. If the staged artifact has expired
(retention 1 day), rerun the implement/fix-review packet to stage a
fresh patch and review that instead.

Edit-job credential boundary: the checkout persists no credentials
and Claude's token is read-only for contents, but the pinned Claude
Code Action may configure git auth from that token while it runs.
The boundary is the token's read-only permissions plus the separate
write jobs, not the absence of credentials during the Action run.

## Evidence and attestation

Each Ready evidence entry is an unedited owner comment on the PR with one
`<!-- review-evidence:v1 -->` block containing single-token fields:
`reviewer-model`, `reviewer-family`, `review-head`, `review-pr`,
`review-verdict: approval-equivalent`, `review-request-id`,
`blockers: none`, and verification fields `stage1-result`,
`stage1-reason`, `stage2-result`, `stage2-reason`, `mutation-result`,
`mutation-reason`. Each result is `pass` (reason `none`) or
`not-applicable` (reason is a short token explaining why).

Anthropic review never counts for a Claude-authored PR. Ready requires a
Meta-family seat plus at least one other distinct non-Anthropic family;
Gemini/Google alone does not fill the Meta seat. Accepted
`reviewer-model` tokens (exact allowlist; `reviewer-family` must match):
`muse` (meta), `dot`/`codex`/`chatgpt` (openai, one family, not three
seats), `gemini` (google), and `claude`/`claude-code` (anthropic, parsed
but never counted for a Claude-authored PR). Any other token HOLDs.

`review_attestation` binds every evidence comment:

```text
owner-or-orchestrator-attribution-declaration:not-mechanical-proof;comment:<id>:<family>:<head>:<review-request-id>:<verification-sha256>
```

The verification digest is the SHA-256 of
`stage1-result=<v>|stage1-reason=<v>|stage2-result=<v>|stage2-reason=<v>|mutation-result=<v>|mutation-reason=<v>`
using the exact evidence values. The attestation is an attribution
declaration, not mechanical proof of reviewer identity.

Edit detection is `created_at == updated_at` at second resolution: an
edit within the creation second is not detected. The attestation binds
family, exact head, request ID, and verification digest, and the gate
revalidates those fields; unbound prose in the comment is not evidence.
This is not complete tamper-proofing of the comment body.

## Serialization

The orchestrator must not issue the next packet for the same Issue
until the previous request's result is confirmed: DONE or HOLD, or
STAGED for an implement or fix-review run, which never pushes and
ends there whatever comes next (its publish, a rerun after the staged
artifact expired, or a fix after pre-push review blockers). Confirm
also that the run itself concluded, since a late step failure can
still post a HOLD after STAGED. Only DONE, HOLD, and STAGED comments
posted by `github-actions[bot]` (the workflow token) count as
results. Postflight and the Ready gate likewise count a comment as
an existing DONE record only when `github-actions[bot]` posted it,
its first line is exactly the DONE marker, and a `- head:` line
names the head being reported. A comment by anyone else that quotes
the marker, or a workflow comment that only mentions it, does not
suppress the notification. Edit jobs use a separate per-Issue
concurrency group from postflight/Ready on purpose:
merging them into one group would make jobs of the same workflow run
queue against each other. Postflight and Ready share one group, so
writes are serialized, but a second packet issued early can still
start an edit job from a stale head, burn Claude quota, and then HOLD
on head/tree mismatch in postflight. Waiting for that result is an
orchestrator obligation, not something the workflow enforces.

## CI and Ready

Postflight dispatches `ci.yaml` from master (never the PR branch) with
`pr_number` and `expected_head`. Because the dispatch ref is master,
the workflow run and its `ci-required` check-run are attached to the
master SHA, not the PR head; the gate finds the run by run-name
(PR/head) plus master `head_sha`, then reads that run's `ci-required`
job by run ID and its ci-context annotation. Several PRs dispatched
against the same master SHA are told apart by run-name and run ID.
The gate scans dispatch history newest-first and stops at the latest
completed run for this PR/head (at most 5 pages of 100); it never
fetches the whole history. If no completed matching run is in that
window, Ready HOLDs and postflight redispatches instead of paging
deeper. If the latest completed matching run succeeded but a newer
run for the same PR/head/master context is still in progress, Ready
may proceed on the completed success: the in-progress run
revalidates the identical merge result, so waiting would only
re-prove the same context. A newer completed failure, by contrast,
overrides an older success. If the in-progress run later fails, the
final gate must treat the Ready PR as not CI-proven and recheck the
latest CI before merge. The ci-context annotation, changed paths, the
full delegation commit range (author/committer and parent chain),
evidence, and PR body are all revalidated at Ready. If revalidation
of an already-Ready PR fails, the gate returns it to Draft and
reports HOLD.

GitHub's own merge commit (`merge_commit_sha`) is not part of the
proof: GitHub does not
recompute `refs/pull/<N>/merge` when master moves, so its parents
can stay pinned to an old master indefinitely. Dispatched CI
therefore constructs the merge of [current master ref, exact head]
locally at run time and records the resulting merge tree in the
ci-context annotation. Master movement is recovered by a fresh
redispatch, never by merging master into the delegation branch.

Branch-protection prerequisite: this gate does not configure or
verify GitHub branch protection/rulesets. Dispatched CI attaches its
`ci-required` check-run to the master SHA, not the PR head, so a
server-side required-status-check rule keyed to the PR head is not
satisfied by the dispatched run; that is why proof (a) below is
mandatory rather than an alternative. Ready is not proof that
protection will allow merge, and the final gate must recheck
mergeability and protection state.
Accordingly the Ready gate does not HOLD on `mergeable_state`
`blocked`, `behind`, or `draft` by themselves: measured on PR #497,
a Draft PR whose CI had succeeded still reported `blocked`, because
the value only aggregates protection requirements the gate verifies
through its own evidence (both CI proofs, review
evidence, paths), and `behind` only states the branch position
while the gate verifies the merge result against current master
directly. The concrete defect states `dirty` and `unknown` do HOLD.

CI proof at Ready requires both: (a) a normal `pull_request` CI
run on the exact head — the only proof whose `ci-required` check
attaches to the head and can satisfy the master ruleset — and (b)
the master-dispatched CI with its ci-context annotation, which
binds the master ref at dispatch time, the exact head, the PR, and
the locally constructed merge tree. Proof (a) alone says nothing
about which master the head was validated against, so a success
earned against an old master cannot carry Ready after master
moves; proof (b) alone cannot satisfy a head-keyed ruleset. Per
GitHub documentation, a PR created by a workflow using
`GITHUB_TOKEN` does not start its `pull_request` runs
automatically: the run is created awaiting approval and an owner
must approve it before it starts. That approval is a counted
intervention, as is a manual dispatch.
The gate binds a head run to this PR by its `pull_requests` entry,
branch, and exact head, and requires the run's `ci-required` job to
have succeeded on the head SHA. The author/committer strings in the
delegation commit range are a consistency filter, not proof of
origin (they are forgeable); origin binding is postflight's lease
push plus the exact head recorded in the PR-body metadata and
review evidence.

Dispatched CI cache isolation: a `workflow_dispatch` run of
`ci.yaml` executes the PR merge tree under the master ref, so its
actions/cache scope would be master's, and the default cache
access for that trigger is write. Skipping the cache step alone
would not close the save path: the job token's cache access is a
server-side grant that code executed by the job could use
directly. The `checks` job therefore declares `cache-mode: read`
(enforced server-side on its token) for every trigger, and
additionally skips the cache step on dispatch runs (no restore,
no save; the tools are downloaded fresh). The jobs that never
use the cache (`secrets-scan`, `docker-router-regression`,
`ci-required`) declare `cache-mode: none`. The shared aqua cache
has exactly one writer: the `aqua-cache-seed` job, which runs
only on push to master — reviewed code — and populates the same
key the `checks` job restores with. The secret scan runs in the
separate `secrets-scan` job, which executes no repository code
(checkout, inline range derivation mirroring
`scripts/ci-gitleaks-range.sh`, and a pinned checksum-verified
gitleaks binary only). `ci-required` depends on checks, router,
and secrets-scan. Dispatch context derivation (in `ci.yaml` and in
postflight's dispatch matching) takes the current base from the
master ref, never from the PR object's `base.sha`, which can lag
the ref after master moves.

The staging/package deterministic scans match high-confidence patterns only.
Generic passwords and unknown token formats can pass
them, so the edit job also runs the full pinned gitleaks scan over
the whole package directory before the artifact is uploaded: the
repository is public, a secret that reached the artifact could not
be recalled by stopping publish, and the publish range scan never
sees `report.md` because it is not part of any commit. Publish
additionally runs the full gitleaks scan over the exact range
before any push, and dispatched CI repeats the full scan after the
push. Both gate scans run with a gate-written config that only
extends the built-in default rules, plus
`--ignore-gitleaks-allow`, so a config planted in the scanned
tree and inline allow markers in the scanned content cannot
suppress findings. A `.gitleaksignore` cannot suppress them
either: `--gitleaks-ignore-path` points at a gate-owned empty
directory (which neutralizes the file gitleaks would load from
the working directory), a package directory containing a
`.gitleaksignore` fails closed, and for the publish range scan
the gate holds a worktree `.gitleaksignore` aside for the
duration of the scan — the pinned binary loads one from the
scan target's root regardless of the ignore path, so the flag
alone is not enough. Package provenance is verified, not assumed: postflight
checks that the source run named by the packet (or the current run)
is a `claude.yml` run on the `issue_comment` event before it trusts
any artifact attached to it, in addition to the artifact name,
digest, and manifest checks. API-call count, duration,
interventions, and token savings must be measured in real runs
before any gate revalidation is simplified.

An invalid Ready packet (malformed, expired, wrong head/evidence
shape) fails in preflight and changes nothing: in particular it does
not return an already-Ready PR to Draft. Draft-restore on failed
revalidation only happens for a valid packet that reaches the Ready
gate. Until a valid ready packet revalidates it, treat an
already-Ready PR whose revalidation was attempted with an invalid
packet as not Ready-reviewed, and reissue a valid packet promptly.

The canonical postflight DONE record is the PR comment. Implement mode
and an issue-target publish also post a DONE notice with the PR link
to the `report_to` Issue (the publish is what creates the PR, so the
notice the orchestrator waits for must not depend on the earlier
implement run).

Wrapper boundary for the edit job: `wrapper diff`/`diff-stat` show
tracked unstaged changes only. Untracked new files appear only in
`wrapper status`, but packaging stages everything (`git add -A`), so
untracked files under `allowed_paths` are included in the patch and
counted against the path/size limits.

## Recovery

- HOLD/failure: read the run log, fix the cause, and reissue with a fresh
  `request_id`. Do not reuse a request ID.
- Resume / Artifact expiry (postflight already pushed the expected
  commit, then failed or the artifact expired; retention is 1 day):
  preflight detects the
  resume commit and outputs `resume=true`, the Claude edit job is
  skipped, and postflight resumes from the branch/PR body, real
  diff, and CI state without spending edit quota. Canonical recovery
  paths, in order of preference:
  1. Packet reissue (new comment, fresh `request_id`, still-valid
     `expires_at`): a new run with no package artifact, so postflight
     takes the artifact-less resume path. Use this when the packet
     expired, the cause needed a packet change, or the artifact is
     gone.
  2. Re-run all jobs in the same run: preflight re-detects resume and
     skips the edit job; postflight reuses this run's package
     artifact if it still exists (tree-checked against the resumed
     head) or resumes artifact-less if it expired. Only while the
     packet is still unexpired.
  3. Re-run failed jobs only: preflight/edit results are kept, so
     only postflight re-runs against this run's existing artifact.
     This does not re-detect resume; if the artifact is the problem,
     use packet reissue instead.
  Only a nonexistent/expired artifact resumes artifact-less. A
  present package that fails digest, manifest, size, report, or
  secret validation HOLDs even with a resume head; do not treat it
  as expiry.
- Head CI run stuck unfinished: the Ready gate takes its head-CI
  verdict from the newest run bound to the PR, branch, and exact
  head, and an unfinished newest run blocks the proof — an older
  success does not carry it. A run left awaiting approval (the
  normal state for a `GITHUB_TOKEN`-created PR) or stalled
  therefore blocks Ready indefinitely until it is resolved. The
  owner resolves it in the Actions UI: approve the run if it is
  awaiting approval; if it is stalled, cancel it and re-run the
  workflow for the same head (no empty commit — a re-run creates
  the newer run whose completed verdict then decides). Approving
  or re-running counts as an intervention. Then rerun the ready
  packet.
- Master moved or CI context stale: reissue a `mode: redispatch-ci`
  packet (same `expected_head` and lifecycle fields, fresh
  `request_id`) on the Draft PR. The edit job is skipped, postflight
  refreshes the body and redispatches CI from current master for the
  unchanged head; then rerun the ready packet. Head unchanged means
  existing exact-head review evidence still applies. Do not use a
  fix-review packet for this: it would run an edit and change the
  head. Never merge master into the delegation branch to catch up:
  the merge commit and non-delegation commits break the delegation
  commit range and the Ready gate rejects them. Manual `ci.yaml`
  dispatch remains possible but counts as an orchestrator
  intervention.
- Closed PR or closed target Issue: resume/create never resurrects
  them. Retire the old branch (owner deletes/renames it) and start a
  new delegation, or get a user decision.
- Head mismatch or external commit in the range: stop. Do not force-push;
  start a new delegation branch/PR or get a user decision.
- Stale delegation branch for the same Issue: single-writer rejects a
  new delegation while an old `claude/issue-N-*` branch/PR remains.
  The workflow never deletes branches; the owner must delete or
  retire (close the PR and delete/rename the branch) the old one
  first, then reissue. Do not work around this by reusing the old
  branch for a different delegation.
- Ready gate returned the PR to Draft: treat it as not Ready-reviewed,
  fix the cause, and rerun a fresh ready packet.
