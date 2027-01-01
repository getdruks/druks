---
title: "Create your first page"
sidebarTitle: "First app page"
---

In the [Night Watch project](/writing-an-app), open `druks_night_watch/pages.py`. Keep the generated `overview` page. Add this function below it.

```python
@ui.page("/reports/{report_id}")
async def report(report_id: int):
    return ui.Page(f"Report {report_id}", blocks=[ui.Text("Ready for review")])
```

For Docker, [rebuild the image](/operate/overrides). For an editable Python install, restart Druks. In your dashboard, open `/night_watch/reports/7`. The page title is **Report 7**. Replace the sample text with a read from your app.

A page can run again after a refresh or reconnect. Use [an action](/build/ui/action) for a write. To mark a button that adds a report, set [the plus icon](/build/ui/controls) on its link or action.

## What pages are for

Show your own records, decisions and results. Add [GateControls](/build/ui/runs) to let people answer a question on the page or in the Inbox. Use a [section count](/build/ui/layout#section) to show how many records a list holds. Use [Facts](/build/ui/data#facts) to name missing fields and link to the page that fills them in. Compare numbers in a [chart and its table](/build/ui/data#chart). Show dates on a [calendar](/build/ui/calendar) or a [timeline](/build/ui/progress#timeline).

Use the app’s [bot](/build/python/bot) to change a connected service through its API. Keep the service settings with that service.

[Routing](/build/ui/routes) · [Component guide](/build/ui/choose) · [Live updates](/build/ui/live)
