---
title: "Add, edit and remove rows"
---

Use the snake case record name in `/api/apps/<app>/actions/records/<record>`. The paths in this table follow that base.

| Operation | Method and path | Agent tool |
| --- | --- | --- |
| Add | `POST /add` | `<app>_add_<record>` |
| Edit | `PATCH /<row_id>/edit` | `<app>_edit_<record>` |
| Remove | `DELETE /<row_id>` | `<app>_remove_<record>` |

For rows keyed by a sign-in, only the person who signed in can act. [Guest actions](/build/yaml/guests) can reach only that guest’s rows. Omit the guest field.

## Add

A record with a workflow has an add action unless events populate it through `saves`. Supply the title field, or the key if there is no title. Include inputs required by any `onRecordAdd` workflow. An omitted input uses its default. Inputs matching fields populate the row. Other inputs go only to runs.

Supply the target key for a link. If the target lists this record in a `many` field, the new row joins that list. A child key must be unique within its owner’s list.

An invalid value, missing target or ambiguous link returns HTTP 422 with the field name. A duplicate key returns HTTP 409. For a key derived from the title, Druks marks the title field.

Druks checks repository names on add and edit. It uses the installed GitHub App or public access. It stores the canonical name. An unknown or inaccessible repository returns 422. Other upstream errors return 502. A refused add writes nothing.

Success returns 201. Each started workflow has a run ID. Missing requirements appear in `not_started`.

```json
{
  "id": 12,
  "key": "getdruks/druks",
  "message": "**getdruks/druks** added.",
  "started": [{"workflow": "research_vendor", "run": "0197c2f4-6f0e-7c3a-9d53-2f1f5a1f0b11"}],
  "not_started": []
}
```

## Edit

A record needs at least one `editable` field. Send only the fields you changed. Omitted values keep their current values. In the request body, JSON `null` or empty text clears a non-key field. For an MCP tool, [check the argument schema](/connect/tools#tool-errors) before sending `null`. To move a row, supply the new parent key. Nested lists cannot be edited this way. The last write wins.

| Status | Cause |
| --- | --- |
| 404 | Unknown row |
| 409 | Duplicate key in the destination list |
| 422 | Invalid value or field |

Druks writes only changed fields. A link to the same row or a different offset for the same instant leaves the field unchanged. Moving a row changes both parent lists. The update and [triggered runs](/build/yaml/record-change) share one transaction.

Success returns 200 with `id`, `message`, `started` and `not_started`. An unchanged row returns two empty lists.

## Remove

**Deletion cancels live runs before the database transaction finishes.** Even if deletion fails, those runs stay cancelled.

A record with a workflow has a remove action, including records with `saves`. Deletion includes nested rows and their runs. Other links to deleted rows become empty.

Removing a child updates the parent list and [triggers workflows](/build/yaml/record-change) for that change. Cascading deletions and links that Postgres clears do not trigger workflows. Success returns 200 with `message`, `started` and `not_started`.
