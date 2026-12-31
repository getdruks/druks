---
title: "Postmark client"
---

```python
from druks.services.postmark import Postmark

client = await Postmark.get_client()
```

[API reference](https://postmarkapp.com/developer/api/overview)

- [`send_email(body, *, message_stream)`](https://postmarkapp.com/developer/api/email-api#send-a-single-email)
- [`send_email_with_template(body, *, message_stream)`](https://postmarkapp.com/developer/api/templates-api#email-with-template)
- [`get_outbound_message(message_id)`](https://postmarkapp.com/developer/api/messages-api#outbound-message-details)

Keep the message ID for delivery checks. A second send can deliver the email again.

Errors include `PostmarkError`.

[Postmark setup](/services/postmark)
