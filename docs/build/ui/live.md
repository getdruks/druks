---
title: "Refresh a page when data changes"
---

Use `follows` on a `Page` or named `Section` to refresh it when a [subject](/build/python/subjects) changes. Here `Peer` is a stored subject.

```python
@ui.page("/peers/{peer_id}")
async def peer(peer_id: int):
    watched = await Peer.get(id=peer_id)
    return ui.Page(
        title=watched.name,
        blocks=[
            ui.Section(
                name="decision",
                title="Decision",
                follows=watched,
                blocks=[ui.GateControls(watched)],
            )
        ],
    )
```

Give each section a unique `name` on the page. A `snapshot` event tells the dashboard to read the page again and replace the named section. Scroll position, focus and unsent form values outside the section survive the refresh.

Set `follows` on `Page` to replace the entire body. When a page follows one subject, the dashboard also links to that subject’s run history.

## Choose what to watch

- Pass a subject instance to follow that subject’s runs. A run without a subject has no subject stream.
- Pass the subject class to watch every subject of that type. Use this for a list or board.

The dashboard opens the corresponding event stream and reconnects automatically. It discards stale responses.

| Value | Event stream |
| --- | --- |
| `follows=watched` | `GET /api/apps/<app>/<subject type>/<subject id>/stream` |
| `follows=Peer` | `GET /api/apps/<app>/<subject type>/stream` |

Druks serializes the instance as `{"subjectApp": "night_watch", "subjectType": "peer", "subjectId": "7"}`. For the class, `subjectId` is empty.

## When you return to a page

The dashboard shows cached content while it reads the page again. It waits for fresh values for in-place forms and other forms with initial values. Action dialogs and filter-only pages can use the cache.

Answering a question clears the cache for other pages of that app. Returning to one of them reads it again.
