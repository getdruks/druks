---
title: "Outlook Calendar client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.outlook_calendar import OutlookCalendar

client = await OutlookCalendar.get_client(connection)
```

[API reference](https://learn.microsoft.com/en-us/graph/api/resources/calendar-overview)

- `list_calendars()`
- [`list_events(calendar_id, start, end, params=None)`](https://learn.microsoft.com/en-us/graph/api/calendar-list-calendarview)
- `get_next_page(next_link)`
- `get_schedule(body)`
- `create_event(calendar_id, body, *, transaction_id)`
- `update_event(event_id, body)`
- `get_event(event_id, params=None)`
- [`list_event_changes()`](https://learn.microsoft.com/en-us/graph/api/event-delta?view=graph-rest-beta)
- `list_new_events(position)`

Reuse `transaction_id` for retries of the same event. Pass `@odata.nextLink` to `get_next_page` for more results.

[Microsoft setup](/services/microsoft)
