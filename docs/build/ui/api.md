---
title: "Page responses and errors"
---

The dashboard opens `/<app><page path>` and requests the corresponding API route.

```text
GET /api/apps/<app>/pages<page path>
```

The path of the landing page has no trailing slash:

```text
GET /api/apps/night_watch/pages
GET /api/apps/night_watch/pages/peers
GET /api/apps/night_watch/pages/peers/7
GET /api/apps/night_watch/pages/peers/7/history
```

FastAPI validates path parameters against the page function signature. A wrong type returns HTTP 422. Druks requires an authenticated account.

Druks reserves `pages`, `uploads` and `actions` under `/api/apps/<app>`. Using one as a subject type or router prefix prevents startup.

## Page and Follows

These declarations show the [serialized fields](/build/ui/serialization). In Python, use `ui.Page` and supply the subject to `follows`.

```python
class Follows:
    subject_app: str
    subject_type: str
    subject_id: str = ""

class Page:
    title: str
    description: str = ""
    status: SubjectStatus | None = None
    parents: list[Link] = []
    controls: list[Action | Link | Menu] = []
    filters: list[Field] = []
    blocks: list[Block] = []
    follows: Follows | None = None
```

```json
{
  "title": "peer-7",
  "description": "One peer and its last sweep.",
  "status": null,
  "parents": [],
  "controls": [],
  "filters": [],
  "blocks": [{"block": "text", "text": "Healthy."}],
  "follows": {"subjectApp": "night_watch", "subjectType": "peer", "subjectId": "7"}
}
```

`subjectApp` is the app that defines the subject. Two apps can each have a subject with the same type and ID. A subject or its class supplies the app. A page or a review can follow only a subject that its app serves: one that a workflow of the app declares or that a page of the app opens. Any other subject fails with an error that names its type.

```python
page = ui.Page(
    peer.name,
    status=ui.SubjectStatus(peer),
    parents=[ui.Link("Peers", page="peers")],
)
```

`status` puts the [state of the subject](/build/ui/runs) beside the
title. A page with `status` updates when the state of that subject changes.
The page description appears below the title. A separate line shows the active workflow and elapsed time, or the last successful workflow and its finish time.

- `parents` lists breadcrumb links, outermost first. Give each a label.
- `filters` appear above the page. A changed filter updates the URL query and reads the page again. An empty value selects all results.
- `controls` lists [actions, links and menus](/build/ui/controls) in display order. An action in `blocks` stays in the page body.

```python
page = ui.Page(
    "Peers",
    controls=[
        ui.Action(
            label="Add a peer",
            operation="add_peer",
            fields=[ui.TextField(name="repo", label="Repository", is_required=True)],
        ),
        ui.Link("What a peer is", url="https://example.com/peers"),
    ],
    blocks=[ui.Text("Select Add a peer to track another repository.")],
)
```

## Errors

The dashboard keeps the rest of the interface available when a page fails.

| Failure | Result |
| --- | --- |
| A page function raises | HTTP 500 and `PAGE_FAILED` identify the app and page. The exception stays in the server log because it may contain a credential. The dashboard keeps cached content or offers **try again**. |
| The function returns a different type | The same error identifies the returned type. |
| The response fails validation | The dashboard shows an error in the app. For an unknown type label, the error names the block. |
| The stream disconnects | The dashboard reconnects and keeps the last snapshot on screen. |
