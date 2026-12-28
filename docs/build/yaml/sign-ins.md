---
title: "Store a sign-in on a row"
---

Use a personal sign-in as a record key when each account needs private rows. Choose a service that supports personal sign-in. Each row then belongs to the account that connected it.

```yaml
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
      - {name: label, type: text, editable: true}
```

## Add or change the sign-in

Use the service login, or an email address if the service has no login. Druks compares it with your own sign-ins, ignoring case. The [add form](/build/yaml/forms) lists those sign-ins. An unknown login returns HTTP 422 with your available sign-ins.

Druks stores the sign-in ID and displays its current login or email. Deleting a sign-in deletes its row. Revoking it keeps the row. Reconnecting the same sign-in preserves the ID.

## Who can see the data?

Only the owner can see, edit or remove the row, start work on it or access its runs. This applies to agent calls, documents, notifications and answers, even for admins. An agent acts as the account that runs it. Other accounts receive HTTP 404. The list action shows only the caller’s rows and rejects `key` and `search`.

Run access remains private after row deletion. The Activity feed hides the deleted row. In **Studio → Schedules**, other app users see `row <id>` in place of a login. To answer a question, the owner must open the run. Anonymous links cannot answer it.

## Manifest rules

- The service field must be the key. An input of this service type takes one sign-in and no default. Outputs cannot set the key or return a sign-in.
- Other fields, inputs and outputs cannot refer to this record type. It cannot list child records.
- Omit `saves` and `onEvent`. Restrict `onRecordChange` to this record. A workflow without a record cannot follow a private workflow.

Changes, schedules and `onWorkflowFinished` start runs as the owner. If the owner loses app access, a schedule skips that row and records `workflow.not_started` in the feed.

Reconnect the service in Settings if the app needs [permissions](/build/yaml/access) that the original sign-in lacks.
