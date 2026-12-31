---
title: "Let a reviewer change a draft"
---

A reviewer can correct the wording or ask the agent to write another draft. The [refund app](/build/first-app) supports both.

## Edit before approval

Set `editable: true` on a single `text` or `markdown` field without `choices`. Include it in the [approval](/build/yaml/approval#an-approval-in-a-row) and in `ask`.

**Approve** saves changed text and approval in one write. If someone else changed a field, Druks keeps their value unless the reviewer also edited that field. Empty edits and text over the field limit fail validation.

An edit bypasses earlier steps. Put checks for the final text **after** the review. Read the record field there. Edits do not appear in `workflow.answers`.

Slack and Teams show editable text on the last question. For text over 3,000 characters, use the Druks page instead of Slack.

## Ask the agent to revise

```yaml
steps:
  - {name: research, instruction: find_policy}
  - {name: write, instruction: draft}
  - {name: review, ask: [reply], approves: approval, requestChanges: write}
```

**Request changes** requires a note. Druks repeats `write` and `review`, including their conditions. It leaves `research` alone. Each request replaces `workflow.note`. Before the first request, it is null. Use `{{ workflow.note }}` in the prompt or `needs: [note]` on a revision-only step.

Choose an earlier step in the same workflow. Keep `once: true` outside the repeated steps. Reserve `note` for Druks in inputs, outputs and record fields.

## What survives a revision?

A step can read the previous draft before it answers. The new answer replaces the old one. A skipped step loses its previous outputs. Missing and null outputs clear prior values in the workflow and row. A matching workflow input regains its original value. Record keys and keyed child rows remain.
