---
title: "WhatsApp via WAHA"
---

## Connect WAHA

Use [WAHA](https://github.com/devlikeapro/waha) to link a WhatsApp number to Druks Chat.
If the [service is managed](/connect/access), proceed to [link a number](/services/waha-number).

1. Run WAHA alongside Druks with the NOWEB or GOWS engine. Other engines cannot link.
2. Set `urls.webhook_host` or `urls.endpoint`. WAHA must reach `https://<webhook-host>/_external/waha/events/`.
3. Enter the WAHA address and admin key in **Settings → Connections → WhatsApp**.

Druks first checks the credentials when you link a number.
It uses the admin key to create and remove sessions and session keys.
Other calls use the number’s session key.
Druks configures each session to ignore status updates, channels and broadcasts. It rejects events without a valid HMAC SHA-512 signature.

[Link a number](/services/waha-number). For the Meta API, use [WhatsApp Cloud](/services/whatsapp-cloud).
