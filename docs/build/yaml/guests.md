---
title: "Limit guests to their own rows"
sidebarTitle: "Guest records"
---

Use a `guest` field when callers or WhatsApp senders need to manage their own records. An admin must [allow the app on the number](/use/agent-channels#guest-access).

```yaml
apiVersion: druks/v1
kind: App
name: bookings
records:
  - name: Request
    fields:
      - {name: reference, type: text, key: true}
      - {name: sender, type: guest}
workflows:
  - name: review_request
    record: Request
    runs: {onDemand: true}
    steps:
      - {name: review, ask: [reference]}
```

When a guest adds a request, Druks fills `sender` from the conversation. A call and a WhatsApp message from the same phone number identify the same guest. Without a number, Druks uses the channel’s sender ID. Each anonymous call gets a new ID. A page shows the phone number, and “A guest without a phone number” in place of a sender ID. Rows added by operators have no guest.

## What guests can do

Generated actions let guests list, change or remove their own rows and start workflows on them. Links and lookups cannot reveal another guest’s row. Guests cannot use records without a `guest` field or start workflows without a record.

**Workflow steps can reach other guests’ rows.** Check what a step returns to the caller. A step can read `sender` as text. It cannot change it or use it as `actor`.

## Field rules

The record needs a workflow and cannot use `saves`. Give it at most one `guest` field. Omit `key`, `many`, `choices` and `editable` on that field. Leave it out of inputs, outputs and event mappings.
