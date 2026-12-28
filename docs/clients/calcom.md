---
title: "Cal.com client"
---

```python
from druks.services.cal_com import CalCom

client = await CalCom.get_client()
```

[API reference](https://cal.com/docs/api-reference/v2/introduction)

- [`list_event_types(params=None)`](https://cal.com/docs/api-reference/v2/event-types/list-event-types)
- [`list_slots(event_type_id, start, end, params=None)`](https://cal.com/docs/api-reference/v2/slots/get-available-time-slots-for-an-event-type)
- [`create_booking(body)`](https://cal.com/docs/api-reference/v2/bookings/create-a-booking)
- [`reschedule_booking(booking_uid, body)`](https://cal.com/docs/api-reference/v2/bookings/reschedule-a-booking)
- [`cancel_booking(booking_uid, body=None)`](https://cal.com/docs/api-reference/v2/bookings/cancel-a-booking)

List free slots before booking. Keep the booking UID for changes. A retry can create another booking.

Errors include `CalComError`.

[Cal.com setup](/services/cal-com)
