---
title: "Write an update in a row’s Activity tab"
sidebarTitle: "Row activity"
---

Use `announce` to tell a reviewer what a step did. For example, replace the `write` step in the [refund app](/build/first-app) with this entry.

```yaml
- name: write
  instruction: draft
  announce: "Drafted a reply for ticket **{{ record.ticket }}**."
```

The step posts a Markdown sentence after it writes its outputs. The template can read `record`, `now` and `workflow`, including this step’s outputs. Use it on any step except `fail` in an App workflow with a record.

- A repeated step posts only after the attempt that meets its condition.
- A [revision](/build/yaml/revisions) can post again. A skipped step or replay of a completed step adds nothing.
- If the template fails, Druks posts the step name and logs the error. The workflow continues.

## What the reviewer sees

A record with an `ask` or `announce` step gets **Activity** as its last tab. It shows up to 200 entries, newest first. **What happened** on Overview shows the latest three.

Entries include manual starts, questions, decisions, notes, failures and step messages. Field updates alone add no entry. Reviewers also see entries from visible parent and child rows at any depth. Siblings in the same list stay separate.
