---
title: "Action requests and responses"
---

Use the `operation_id` of a write route in the same app. Duplicate IDs or multiple methods per ID fail at startup. A missing operation or a GET target fails when Druks builds the page.

## Request

The dashboard reads write operations from `GET /api/apps`. It combines the [action](/build/ui/controls) arguments and field values. Duplicate keys fail at page creation. The route receives path parameters and a flat JSON body. Avoid aliases and query parameters. For one body field, use `Body(embed=True)`.

```python
@router.post("/notes/{note_id}/archive", operation_id="archive_note")
async def archive_note(note_id: int, reason: Annotated[str, Body(embed=True)]):
    ...
```

For `note_id=7` and `reason="Duplicate"`, the request uses the path `.../notes/7/archive` and body `{"reason": "Duplicate"}`. The route enforces identity and access. The shell blocks a second submission while the first is pending.

On a page, a [form](/build/ui/forms) that calls a `PATCH` route sends only changed inputs. Give each body field a default. This preserves updates that other people or workflows made to untouched fields. Action dialogs and forms in Slack or Teams submit all inputs.

## Response

```json
{"id": 7, "message": "**Note 7** archived."}
```

Return `message` to show a success notice. Use double asterisks for emphasis. Without a message, the shell adds “done.” to the button label. A change-triggered form skips this notice.

On rejection the form keeps its inputs. For HTTP 422, errors whose `loc` ends with a field name appear at that field. Other errors appear in the notice. [Secret fields](/build/ui/uploads) hide server text.

## Navigation after success

An action’s `link` opens its destination. A response containing only `{"url": "https://example.com"}` can also open an absolute HTTP or HTTPS address. Otherwise `refresh` controls the next read.

| `refresh` | Result |
| --- | --- |
| `page` | Read the entire page. This is the default. |
| `region` | Read the nearest enclosing named `Section`. The page fails validation without one. |
| `none` | Keep the current view. |
