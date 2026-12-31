---
title: "Save an event to a record"
---

Use `saves` to insert or update one row per key. A record with `saves` has no manual add action.

```yaml
records:
  - name: Ticket
    fields:
      - {name: url, type: text, key: true}
      - {name: title, type: text}
      - {name: labels, type: text, many: true}
      - {name: stage, type: text, editable: true}
    saves:
      onEvent:
        ticket.created: {}
        ticket.updated: {}
```

## Map the event

Use `when` to filter events. Templates can read `event`, `now`, `duration` and `time`. Apply the [event filters](/build/yaml/events) before processing bot messages.

The key and fields use matching event names unless you override them in `fields`. A template can combine two values into one text key. In the example, `stage` stays unchanged because the ticket events supply no field with that name.

- A missing event field leaves the stored value unchanged. Druks also skips a mapping if its template reads a missing field.
- An explicit null, empty string or empty list can clear a field. Supply a linked row’s key to set a link.
- For an `agent` field, map the public agent’s slug explicitly under `fields`. Druks ignores an event field of the same name.
- An event cannot directly supply a list of child records, a file, an approval, a guest or a user. A personal watcher supplies the signed-in user separately.

Druks converts each value to the field type and writes only changes. A timestamp without an offset uses UTC.

If a key, link, template or field value is invalid, Druks skips that record and logs the reason. Other subscribers still receive the event. An event can overwrite manual edits. It never removes a row.

## Save a nested row

```yaml
records:
  - name: Ticket
    fields:
      - {name: reference, type: text, key: true}
      - {name: stages, type: Stage, many: true}
    saves:
      onEvent:
        ticket.transitioned:
          fields:
            reference: "{{ event.ticket_id }}"
  - name: Stage
    fields:
      - {name: stage, type: text, key: true}
      - {name: assignee_name, type: text}
    saves:
      in: Ticket.stages
      onEvent:
        ticket.transitioned:
          when: "{{ event.source == 'linear' }}"
          lookup:
            Ticket.reference: "{{ event.ticket_id }}"
          fields:
            stage: "{{ event.status }}"
```

Use `saves.in` to identify the parent list. Define the parent first. Keys in the list are unique within that parent.

Without `lookup`, the event must contain the parent key under the same name. To match another event value, set `lookup` to the parent key or one `text` field without `many`. For example, `Ticket.thread: "{{ event.thread_id }}"` matches a ticket by its mail thread. If the value is empty or matches zero or several parents, Druks skips the child and logs the reason.

A new or changed child also changes the parent list. [Record change rules](/build/yaml/record-change) apply.

## Save from a sign-in

**Everyone who can use the app can read saved items.** For private work, use a [workflow without a record](/build/yaml/sign-in-events).

This record saves the subject of each new message from the [Gmail watcher](/recipes/google-watch-gmail).

```yaml
records:
  - name: Email
    fields:
      - {name: message_id, type: text, key: true}
      - {name: subject, type: markdown}
      - {name: recipient, type: user}
    saves:
      onEvent:
        gmail.email_received: {}
```

A watcher that requires personal sign-in needs exactly one `user` field on the record. For a service that also accepts a shared key, the field is optional.

A personal event fills the field with the person who signed in only when the record has one `user` field and it is empty. A shared event leaves it alone. A step with [`actor: recipient`](/build/yaml/as-user) can use that person’s sign-ins.

The person must allow the app on the sign-in and retain app access. A revoked sign-in cannot save rows. Records keyed by a service cannot use `saves`.

## Which workflows run?

Druks saves the records before it starts workflows. A new top-level row triggers `onRecordAdd`. Nested rows skip that trigger. Changes follow [record change rules](/build/yaml/record-change). A scheduled time starts work as the default account.

Non-field inputs use matching event values without defaults. Check `workflow.not_started` for invalid inputs, missing requirements or access refusals.

**Choose one trigger per effect.** Combining `onEvent` and a record trigger can start two runs for the same delivery. Do not write an event that triggers the same workflow indefinitely.
