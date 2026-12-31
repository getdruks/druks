---
title: "Start on a record change"
---

**Check how many rows match.** If 200 peers link to one product, a product change can start 200 runs. Druks sets no limit on this count.

For a workflow on `Peer`, this rule watches two fields on the current peer and any change to a linked `Product`.

```yaml
runs:
  onRecordChange: [Peer.profile, Peer.notes, Product]
```

Name a record to watch all its fields, or list specific fields. Do not mix `Peer` and `Peer.profile` in the same rule.

## Which rows start work?

- A change to the workflow’s own record starts work on that row only. Other rows of the same type that link to it do not start.
- A change to another record starts work on each row with a direct link to it, including a `many` list. Druks follows one link only.
- To process each new or changed child, put the workflow on the child record and watch that record. Watching the parent list can start work for every child of that parent.

A field changes when its value changes, including when a new row receives a value. Adding or removing a child changes the parent list. Saving a different list through a step also changes it. Watch the child record to detect a direct edit to a child that stays in the list.

## When does a change start a run?

One action or step starts a workflow at most once per row. A workflow cannot trigger itself through its own writes. A queued run can handle another change. It reads the row when it starts.

An action uses the caller’s account. A step uses the account of the writing workflow. [Input rules](/build/yaml/triggers) apply. If the account lacks access or `needs` is empty, the writing run records the reason and continues.

Druks identifies starts in the write transaction and starts the runs after the step. DBOS reuses recorded starts on replay. If Druks stops between the database commit and the step checkpoint, a retry can see no change and miss the start.
