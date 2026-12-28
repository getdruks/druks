---
title: "Calendly client"
---

```python
from druks.services.calendly import Calendly

client = await Calendly.get_client()
```

[API reference](https://developer.calendly.com/api-docs/overview/api/reference)

- [`get_current_user()`](https://developer.calendly.com/api-docs/calendly-api/users/get-current-user)
- [`list_event_types(params)`](https://developer.calendly.com/api-docs/calendly-api/event-types/list-event-types)
- [`list_scheduled_events(params)`](https://developer.calendly.com/api-docs/calendly-api/scheduled-events/list-scheduled-events)
- [`list_invitees(event_uri, params=None)`](https://developer.calendly.com/api-docs/calendly-api/scheduled-events/list-event-invitees)
- [`create_scheduling_link(event_type_uri)`](https://developer.calendly.com/api-docs/calendly-api/scheduling-links/create-scheduling-link)
- [`create_webhook_subscription(body)`](https://developer.calendly.com/api-docs/calendly-api/webhooks/create-webhook-subscription)
- [`delete_webhook_subscription(webhook_uri)`](https://developer.calendly.com/api-docs/calendly-api/webhooks/delete-webhook-subscription)

Choose user, group or organization scope according to the token owner’s role. Check existing webhook subscriptions before creating one.

Errors include `CalendlyError`.

[Calendly setup](/services/calendly)
