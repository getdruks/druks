---
title: "Brevo client"
---

```python
from druks.services.brevo import Brevo

client = await Brevo.get_client()
```

[API reference](https://developers.brevo.com/docs/getting-started)

- [`get_contact(identifier)`](https://developers.brevo.com/reference/get-contact-info)
- [`create_contact(body)`](https://developers.brevo.com/reference/create-contact)
- [`update_contact(identifier, body)`](https://developers.brevo.com/reference/update-contact)
- [`send_email(body, *, idempotency_key)`](https://developers.brevo.com/reference/send-transac-email)

Use a UUID for `idempotency_key`. Reuse it for retries of the same email. A new key can send another copy.

Errors include `BrevoError`.

[Brevo setup](/services/brevo)
