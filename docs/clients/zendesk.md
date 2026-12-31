---
title: "Zendesk client"
---

```python
from druks.services.zendesk import Zendesk

client = await Zendesk.get_client()
```

[API reference](https://developer.zendesk.com/api-reference/ticketing/introduction/)

- [`search_tickets(query)`](https://developer.zendesk.com/api-reference/ticketing/ticket-management/search/#export-search-results)
- `list_new_tickets(position)`
- [`get_ticket(ticket_id)`](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#show-ticket)
- [`list_comments(ticket_id)`](https://developer.zendesk.com/api-reference/ticketing/tickets/ticket_comments/#list-comments)
- [`create_ticket(body, *, idempotency_key)`](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#create-ticket)
- [`update_ticket(ticket_id, body, *, updated_stamp="")`](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#update-ticket)

Set `ticket.comment.public` explicitly. Use `False` for an internal note and `True` for a customer reply. Omitting it raises `ValueError`.

Pass the ticket’s `updated_at` as `updated_stamp` to detect competing updates. If Zendesk returns HTTP 409, read the ticket again before retrying. Repeating an update can duplicate a comment.

API failures raise `ZendeskError`.

[Zendesk setup](/services/zendesk)
