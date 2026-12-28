---
title: "Resend client"
---

```python
from druks.services.resend import Resend

client = await Resend.get_client()
```

[API reference](https://resend.com/docs/api-reference/introduction)

- [`send_email(body, *, idempotency_key)`](https://resend.com/docs/api-reference/emails/send-email)

Use the same idempotency key for retries of the same email. Change the key for a new message.

Errors include `ResendError`.

[Resend setup](/services/resend)
