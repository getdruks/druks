---
title: "Commit related writes together"
---

Use [`druks.db.atomic()`](/build/python/imports) when writes must commit together. The block holds a connection until it commits or rolls back. Keep calls to other services outside it.

A [replay](/build/recovery) can repeat a committed write if the step stopped before its checkpoint. Here, closing the same [reports](/build/python/models) twice leaves them closed.

```python
from druks.db import atomic
from druks.workflows import Workflow, step

from .models import Report


class CloseReports(Workflow):
    async def run_multistep(self, report_ids: list[int]) -> None:
        await self.close_reports(report_ids)

    @step
    async def close_reports(self, report_ids: list[int]) -> None:
        async with atomic():
            for report_id in report_ids:
                report = await Report.get(id=report_id)
                report.status = "closed"
                await report.save()
```

An HTTP request commits once before the response. In a step, each read or write outside `atomic()` commits separately.

Use `druks.db.db_session()` in a request, a step or a workspace’s `prepare()`. A workflow body has no session. Load any fields you need before the step returns a detached row. `await self.subject`, `start()`, `dispatch()`, `cancel()` and `answer()` open their own sessions.
