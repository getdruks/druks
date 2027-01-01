---
title: "Show a month of events"
sidebarTitle: "Calendar"
---

Pass a date in the selected month and [timeline items](/build/ui/progress#timeline) to `ui.Calendar`. This example marks a check-in on the first day of each month.

```python
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from fastapi import Depends

from druks import ui
from druks.accounts import Account, current_account


@ui.page("/visits")
async def visits(month: date | None = None, account: Account = Depends(current_account)):
    zone = ZoneInfo(account.local_timezone)
    selected = month or datetime.now(zone).date()
    start = datetime.combine(selected.replace(day=1), time(9), tzinfo=zone)
    visit = ui.TimelineItem(when=start, title="Team check-in")
    return ui.Page("Visits", blocks=[ui.Calendar(selected, [visit])])
```

Weeks start on Monday. When you load events, include the days from neighboring months that complete those weeks. The calendar groups events by local day in the reader’s timezone. On days with more than four events, it shows warnings and failures first, then the earliest other events. Select the count to see the rest. On a phone, only days with events appear.

Month controls change only the `month` query parameter. They set it to the first day, for example `?month=2026-12-01`.
