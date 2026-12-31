---
title: "Create a Python app"
sidebarTitle: "First Python app"
---

Use `uv` and Python 3.11 or later. Run these commands in the parent directory for your project.

```bash
uvx --from druks druks create app night-watch
cd druks-night-watch
uv sync
uv run druks check app night_watch
```

The check loads the generated app without a running server. The scaffold creates the `druks-night-watch` distribution and the `druks_night_watch` package. Its `druks.apps` entry point registers the app as `night_watch`.

```toml
[project.entry-points."druks.apps"]
night_watch = "druks_night_watch.app:NightWatch"
```

## Load the app in Druks

This step requires access to the server. On Cloud, you can run the local check above without installing the app in your cloud.

- For local Docker or a self-hosted Compose server, [build a web image with the app](/operate/overrides).
- If Druks runs directly in a Python environment, activate it. Run `uv pip install -e /path/to/druks-night-watch`, then `druks check app night_watch`. Restart Druks.

Open `/night_watch` in the dashboard. The generated page shows **This page is Python. The dashboard renders it.** If discovery fails, [check the package layout](/build/python/package).

[Run the example tests](/build/python/test) · [Write a workflow](/build/python/workflows) · [Add a page](/druks-ui) · [Public imports](/build/python/imports)
