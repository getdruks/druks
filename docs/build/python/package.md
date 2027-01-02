---
title: "Register the app package"
---

Druks loads an app through its [`druks.apps` entry point](/writing-an-app). Put its code in the following modules. The generated project includes the common ones.

| Path | Contract |
| --- | --- |
| `app.py` | `App` subclass, instructions, app settings |
| `workflows.py` | durable `Workflow` and `Gate` subclasses |
| `tasks.py` | Optional `@task` background functions |
| `models.py` | SQLAlchemy models with `<app>_` table names, `StoredSubject` among them |
| `contracts.py` | `InstructionOutput` contracts |
| `schemas.py` | HTTP responses and subject summaries |
| `routes.py` | FastAPI routers |
| `pages.py` | `@page` declarations that return `Page` objects |
| `subscribers.py` | signal reactions |
| `hooks.py` | Optional hooks on instructions, this app's or another app's |
| `webhooks.py` | Optional authenticated provider deliveries |
| `services.py` | Optional `Service` declarations for shared service credentials |
| `migrations/versions/` | this distribution's Alembic history |
| `dist/` | optional built frontend module, mounted inside the shell (served under `/app/<name>`) |

Druks recursively discovers leaf modules named `workflows`, `tasks`, `routes`,
`pages`, `subscribers`, `hooks`, `webhooks`, `services`, and `channel`. Druks
does not discover a capability hidden in `workflow.py`. Ordinary names such as
`policy.py` and `workspace.py` have no import side effect unless a discovered
module imports them.

## Declare the app

```python
from druks.apps import App

class NightWatch(App):
    name = "night_watch"
    icon = "telescope"
    description = "Checks repositories after hours."
```

Druks uses the app class directly. Keep request and run state out of class attributes. Druks
mounts every router found in its `routes` modules under `/api/apps/night_watch`. It
supplies transcript routes. It serves `druks_night_watch/dist/` under
`/app/night_watch` when that folder contains `entry.js`.

An app writes files outside the database only under `App.get_data_dir()`,
`<DRUKS_DATA_DIR>/apps/night_watch`, which Druks creates on first use. A
downloaded tool binary or a tool's state directory goes there, never under
`~`. The process user has no writable home. Only the data directory survives a
release.
