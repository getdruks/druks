---
title: "List rows and start runs"
---

## List rows

Use `GET /api/apps/<app>/actions/records/<record>` or `<app>_list_<record>`. The newest IDs come first. Results omit [calculated numbers](/build/yaml/metrics). Use the row ID to edit, remove or start work.

```json
{
  "rows": [
    {
      "id": 7,
      "key": "acme/billing",
      "owner": null,
      "fields": {"repo": "acme/billing", "stage": "watched"}
    }
  ],
  "next_cursor": null
}
```

| Argument | Effect |
| --- | --- |
| `limit` | Return 1–200 rows. Default 50. |
| `before` | Supply the previous `next_cursor`. A null cursor ends the list. |
| `key` | Match the key exactly. The result then includes Markdown fields. A child key can match multiple owners. |
| `search` | Case-insensitive substring of the key |

Records without keys and [sign-in records](/build/yaml/sign-ins) reject `key` and `search` with HTTP 422. Links return an ID and key or null. Read child records through their own list. `owner` identifies the parent record, ID and key.

## Start a workflow

An authorized caller can start an App file’s `onDemand` workflow with `<app>_start_<workflow>` or one of these routes.

- Row — `POST /api/apps/<app>/actions/records/<record>/<row_id>/workflows/<workflow>/start`
- No row — `POST /api/apps/<app>/actions/workflows/<workflow>/start`

Send inputs in the body. Omit the body for a workflow without inputs. Omitted values use defaults. An input named after a field falls back to the row instead. The workflow writes changes at its first checkpoint. GitHub resolves repository names.

A missing row returns 404. Ambiguous or unknown link keys and empty `needs` return 422. Druks checks inputs first, then row fields. A dotted name follows one link. Empty lists, empty strings, null and false fail the check. Zero passes.

## Queued starts

One run per workflow and row executes at a time. A waiting run reads its row when it begins. Starts with inputs queue separately, in order. A start without inputs can reuse a waiting run. A retry already read the row and cannot absorb another start.

Both queued and immediate starts return 202.

```json
{
  "id": "0193f1d2-7c4e-7a10-9b5e-3f2a1c8d9e01",
  "message": "**Research vendor** started for getdruks/druks."
}
```
