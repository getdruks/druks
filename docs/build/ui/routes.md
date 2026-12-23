---
title: "Declare pages and routes"
---

In `pages.py`, declare routes relative to the app path. Replace each `...` with a `ui.Page` return value.

```python
from druks import ui

@ui.page("/")
async def overview():
    return ui.Page("Overview", blocks=[ui.Text("Peers this install tracks.")])

@ui.page("/peers")
async def peers(): ...

@ui.page("/peers/{peer_id}")
async def peer(peer_id: int): ...

@peer.child("/history")
async def peer_history(peer_id: int): ...
```

Use the function name in `ui.Link` and, for static top-level pages, in `App.navigation`. Set `label` on the decorator to override the default label. The function returns `ui.Page`.

## Route rules

- Declare at most one `/` landing page. Without one, Druks shows subject tables unless the app supplies a React home.
- Use one named, required argument per path parameter. Extra parameters need defaults and bind query filters. Positional-only and variadic parameters fail at startup.
- Reserve `run` and `parkedAt` for decisions and `edit` for [in-place forms](/build/ui/forms). Keep them out of query filters.
- A child inherits its parent’s parameters. Add new required ones only in its relative path. One child level is allowed.
- Children without new parameters appear as tabs after the parent in declaration order. Use a link to open other children.
- Page names and path shapes must be unique. `/{id}` and `/{slug}` conflict. At each segment a literal wins over a parameter, then a catch-all. A catch-all must be last.

## Open a decision

To show a decision on the existing `peer` page, replace its decorator. `Peer` is a [subject class](/build/python/subjects).

```python
@ui.page("/peers/{peer_id}", subject=Peer)
async def peer(peer_id: int): ...
```

The route must have exactly one parameter. Druks fills it with the subject ID.
An app can declare one decision page for each subject type.

The dashboard keeps the requested run and decision round in the URL. The page
shows controls only for that run. A decision that changed or does not exist shows
an unavailable message. When the operator answers on the page, the page removes
the round from the URL. Ordinary subject links still open the platform subject
page.

## Navigation

`App.navigation` is a flat, ordered tuple of page names:

```python
class NightWatch(App):
    name = "night_watch"
    navigation = ("overview", "peers")
```

Use only static top-level pages. The shell reads page names, labels, paths, parents and navigation from `GET /api/apps`. A [custom frontend](/build/ui/frontend) supplies its own tabs.

A detail page links to the explicit parent, the longest matching path prefix or the landing page. Set `parents` to supply a different path.

A page remembers the navigation page or tab of the app that the person opened it from, with its filters. The browser's Back button and a reload keep it. That page stays selected when the path of the open page is under no other navigation page, unless `parents` names a navigation page first. When the parent of the open page is a navigation page or a tab, the link opens the remembered one instead. A page opened from its address or from outside the app links to its parent.

[Page API](/build/ui/api) · [Live updates](/build/ui/live)
