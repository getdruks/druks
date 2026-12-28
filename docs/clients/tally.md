---
title: "Tally client"
---

```python
from druks.services.tally import Tally

client = await Tally.get_client()
```

[API reference](https://developers.tally.so/api-reference/introduction)

- [`list_forms()`](https://developers.tally.so/api-reference/endpoint/forms/list)
- [`get_form(form_id)`](https://developers.tally.so/api-reference/endpoint/forms/get)
- [`create_webhook(form_id)`](https://developers.tally.so/api-reference/endpoint/webhooks/post)
- [`delete_webhook(webhook_id)`](https://developers.tally.so/api-reference/endpoint/webhooks/delete)

Save the webhook ID. Check the form and callback before replacing a subscription.

Errors include `TallyError`.

[Tally setup](/services/tally)
