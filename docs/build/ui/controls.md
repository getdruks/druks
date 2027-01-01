---
title: "Links and controls"
---

Use `icon="plus"` on a link or action button that adds a record. The icon is optional and appears beside the label in the dashboard.

## Link

```python
class Link:
    block: Literal["link"] = "link"
    icon: Literal["", "plus"] = ""
    label: str = ""
    page: str = ""
    arguments: dict[str, str] = {}
    url: str = ""
    subject: Follows | None = None
    tone: Literal["default", "primary"] = "default"
```

Set exactly one destination. Give standalone links a label. On a value, the value supplies the text. `tone="primary"` affects buttons only.

| Target | Behavior |
| --- | --- |
| `page` | Name a page in the same app. Arguments fill path parameters first and then the query. A missing page marks only the link as broken. |
| `url` | Absolute URLs and `/api/files/{id}` open a new tab. Other `/api/` paths load from the server and open a new tab in Chat. Other relative URLs stay in the shell. |
| `subject` | Open the subject’s page. A built-in app can override its path. Supply a subject instance. |

To let a user connect a service, use `connect_url` on the [scoped service](/build/python/connection). Here the app declares `calendar` with `with_scopes()`.

```python
ui.Link("Add an account", url=MyApp.calendar.connect_url)
```

## Action

```python
class Action:
    block: Literal["action"] = "action"
    icon: Literal["", "plus"] = ""
    label: str
    operation: str
    arguments: dict = {}
    fields: list[Field] = []
    tone: Literal["default", "primary", "danger"] = "default"
    confirm: str = ""
    refresh: Literal["none", "page", "region"] = "page"
    link: Link | None = None
    url: str = ""
```

Set `operation` to a write route’s `operation_id` without the app prefix. Use `fields` to collect input or `confirm` to ask for confirmation. Combining them fails validation. Mark destructive actions with `tone="danger"`. Druks supplies `url` for review context. See [Requests and responses](/build/ui/submit).

## Menu

```python
class Menu:
    block: Literal["menu"] = "menu"
    label: str
    controls: list[Action | Link]
```

Only `Page.controls` accepts a menu. Supply one or more actions or links. Nested menus fail validation. Enter opens the menu, arrows move and Escape closes it.

For fields that stay on the page, use a [form](/build/ui/forms).
