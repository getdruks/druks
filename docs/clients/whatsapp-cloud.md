---
title: "WhatsApp Cloud client"
---

**Check previous sends before retrying.** A repeated step can send a duplicate. Use a separate step without automatic retries.

```python
from druks.services.whatsapp_cloud import WhatsappCloud

client = await WhatsappCloud.get_client()
response = await client.send_message(body)
```

Pass the [message body](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/send-messages). The client adds `messaging_product`. Use `to` for a phone number or `recipient` with `sender_user_id` when `sender` is absent. Read the message ID from `messages`.

- Free-form messages require a customer message within the last 24 hours. Outside that window Meta can return `131047`.
- Use an approved [template](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview) outside the window. Check its name, language and approval for `132001`.

The client raises `WhatsappCloudError` for a rejected request, including a rate limit. Delivery can still fail after acceptance. Check [status events](/events/whatsapp-cloud) and [Meta error codes](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes).

[WhatsApp Cloud API setup](/services/whatsapp-cloud)
