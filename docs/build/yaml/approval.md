---
title: "Ask for approval"
---

Use `ask` to pause a run. For a decision about specific record fields, add `approves`.

## Ask a question

```yaml
steps:
  - {name: scout, instruction: discover}
  - name: clarify
    ask: [profile, questions]
    message: "What should we check about {{ record.company }}?"
  - {name: enrich, instruction: discover}
```

Use `message` to write the question people see in Druks, Slack and Teams. Druks fills the [template](/build/yaml/templates) when the workflow pauses. Without it, Druks builds a heading from the question and its fields. Only a step with `ask` takes `message`.

Druks looks in the workflow first, then in the record. A `many` text field supplies one question per item. Use text, Markdown, files or rows for context. If all values are empty, the run ends. To skip the question instead, use [`needs`](/build/yaml/steps).

**Send answers** gives later steps `workflow.answers` in question order. Blank answers are empty strings. The next `ask` replaces this list. **Stop without answering** ends the run and skips the remaining steps.

## Who answers?

- Shared record — anyone with app access.
- [Personal sign-in](/build/yaml/sign-in-events) or [row tied to one](/build/yaml/sign-ins) — only the owner.
- No record or personal sign-in — the run account or an admin.

To require one person’s approval, [name a reviewer in Python](/build/yaml/python).

## An approval in a row

The [refund app](/build/first-app) declares this field on `Refund`.

```yaml
- {name: approval, type: approval, of: [reply]}
```

Include each covered field in `ask`. Use plain fields, files or [service accounts](/build/yaml/service-accounts). Exclude users, guests, links, lists of rows, sign-ins and approvals.

```yaml
- {name: review, ask: [reply], approves: approval}
```

**Approve** saves the values shown, including edits, as the basis for approval. **Reject** ends the run without saving edits or approval. To let the reviewer send work back, [add `requestChanges`](/build/yaml/revisions).

**Check `needs: [approval]` on the step that acts.** If the row changes, the approval reads as empty until all covered values match. Druks compares files by ID. An approval change can trigger [`onRecordChange`](/build/yaml/record-change).

Read `record.approval.by` for the username and `record.approval.at` for the UTC time. A script can clear approval with `{"approval": null}`. Only a review can grant it.

[See a complete send step](/recipes/google-send-an-email)
