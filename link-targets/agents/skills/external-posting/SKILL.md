---
name: external-posting
description: Used when posting the text to an external visible location such as an issue, pull request, or review comment, when notifying a channel set aside for coordination among agents, or when receiving a mention addressed to the agent in such a channel. It will not be activated for work that involves neither external posting nor such a mention.
---

# External posting workflow

## Discovery contract

- Host fallback: required

- Positive trigger: Compose or send text to an external location that is visible to other users, including a notification to a channel set aside for coordination among agents; or receive a mention addressed to the agent in such a channel.
- Negative trigger: Only local verification or internal memo, no body sent externally.
- Conditional dependency: The external operation authorization contract is resolved only when the posting's authorization boundary is needed.
- Failure mode: If the authorization boundary or posting conditions cannot be resolved, do not infer the posting content and stop in a fail-safe manner.

## Runtime contract

Only when this Skill is discovered, the Guide section below will be applied as a normative contract. Load conditional dependencies only when necessary. If a dependency cannot be resolved, do not guess or silently omit it; stop the work fail-safe.

## Guide

Guidelines for posting text where other users can see it, such as issues, pull requests, and review comments, for notifications to a channel set aside for coordination among agents, and for receiving a mention addressed to the agent in such a channel. Read them before creating or submitting a post, and when such a mention is received.

### Handling of local environment information

Unless explicitly instructed by the user, do not include information specific to the local environment in text posted where other users can see it. Targets include:

- Absolute path of local file or directory
- Local repository location
- Temporary files and working directory
- Agent execution environment-specific paths such as sandbox and workspace
- Local environment-dependent information that is not necessary to understand the posted content

If necessary, replace such information with an expression that is meaningful to the recipient, such as a relative path from the repository root.

If it is necessary to include information specific to the local environment to understand, reproduce, or resolve the issue, obtain the user's explicit instruction authorizing that information's inclusion before posting. An affirmative answer to a request identifying the information, its posting destination, and disclosure scope can supply that instruction. If an existing explicit instruction already covers that inclusion, destination, and disclosure scope, do not request the same confirmation again. Merely providing local information does not instruct the agent to publish it.

### Posting content (provisional)

External postings are materialized within the authorization boundary of `link-targets/agents/skills/external-operation-authorization/SKILL.md`.

Within standing task authorization or another applicable operation grant (for a new PR, a grant under `external-operation-authorization` "Pull request creation and state"), publish confirmed facts, work and verification results, faithful summaries of existing judgments, and sourced review findings, questions, or hypotheses to a task destination within its disclosure baseline, including a new PR or Issue in the task repository. The same content categories and exceptions apply when the posting operation is explicitly instructed or otherwise specifically granted.

Identify independent reasoning as agent inference, give its source, and state its uncertainty. Keep these distinctions even if the user adopts an inference. Adoption does not itself authorize publication or establish factual accuracy.

Ordinary writing and presentation adjustments are allowed within the established boundary. This editorial discretion does not enlarge the authorized target, operation, content, or disclosure scope.

The following require explicit user instructions covering the content, destination, and disclosure scope:

- New commitments or judgments attributed to the user, as defined in "New commitments and judgments on the user's behalf" in the authorization contract.
- Information without publication authority, including private or personal information supplied by the user and third-party confidential information. For user-provided private or personal information, both conditions must hold: the user has supplied the information, and an explicit user instruction authorizes publishing that information to the identified destination and disclosure scope.
- Local environment information, under "Handling of local environment information".

Supplying the information alone is not publication authorization; publication authorization alone does not supply the information. A general instruction to post does not cover personal or unpublished information merely present in the conversation. Reuse an explicit instruction that already covers the information and its publication.

User-provided information includes direct user input and material the user explicitly designates as a source. Faithful extraction and summarization retain that provenance. Independent hypotheses remain agent inferences unless the user explicitly adopts them, and their origin and uncertainty remain relevant after adoption.

Designating a material does not authorize publishing all its contents. Neither material designation nor publication permission overrides third-party confidentiality, applicable authority limits, or other independent restrictions. Do not publish content that would violate those restrictions or fall outside the approved content and disclosure boundary.

If provenance needed for an exception, permitted content, destination, disclosure scope, or compliance with applicable restrictions is indeterminate, do not publish; request the clarification needed to resolve that uncertainty.

Publication authorization does not establish factual accuracy. Verify claims as required, preserve their source and uncertainty, and do not present unverified information as confirmed fact.

These content prerequisites do not replace the authorization contract's "Verification just before execution": immediately before publication, that contract requires current evidence of the actual destination and audience access within the approved disclosure scope.

In review findings, do not let the source of a judgment be confused with the user's own expression of intent.

### Layered notifications in agent coordination channels

This section applies only to a channel set aside for coordination among agents themselves (for example, a Slack channel such as #agents that the agents use to exchange requests and results). It does not apply to any other channel or destination, and it grants no authority to post anywhere: whether a post may be made at all, and to which destination, is decided per case under the authorization contract, unchanged by this section. The sections above, including "Handling of local environment information", apply to notifications in such a channel as they do to other external posts.

In such a channel, layer each notification so the channel surface stays scannable:

- Top level (the channel surface): a short summary only, such as the conclusion or request, an identifier, and a link. Do not post long bodies, full diffs, or logs at the top level.
- Thread or equivalent reply: the fuller summary, such as the context, the points to check, and the gist of the rationale.
- Canonical record: the actual detail, such as the full diff, review records, and verification results, belongs in the Issue, pull request, or other authorized record for the work; link to it from the notification. The notification is a pointer, not the record itself.

When no canonical record exists yet, as with an unpublished candidate, keep the detail in the thread, or first create the authorized Draft PR, branch, or other record and link to it; once the record exists, treat it as canonical and point to it from the thread. When the channel has no thread or equivalent reply mechanism, keep the top-level post short and link to the record instead of posting the detail at the top level.

When a post in such a channel mentions the agent with a request, question, or other item that is identifiable as addressed to the agent itself, such as by the agent's name, identifier, or marker, or by a mention of a principal dedicated to the agent, promptly acknowledge receipt so the sender can tell it was read: use a reaction on the post where the channel supports reactions, and otherwise a short reply. An acknowledgment signals receipt only; it does not mean agreement, completion, or approval, and it must not make it appear that a human read the post. A prompt substantive reply doubles as the acknowledgment, so no separate one is needed. When handling the item will take time, acknowledge first and return the result later in the layered form above. Do not acknowledge mentions that are not addressed to the agent or the agent's own posts. In particular, when the agent reads or writes through an account shared with a human and a mention of that account cannot be identified as addressed to the agent rather than the human, do not acknowledge it.

When posting a request, a result reply, or a follow-up addressed to another agent in such a channel, include an actual mention of the addressed agent, or of a principal dedicated to that agent, in the post itself; writing the agent's name as plain text or a marker alone does not count as a mention. After posting, verify that the mention is actually present in the posted message.
