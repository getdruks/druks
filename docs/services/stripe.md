---
title: "Stripe"
---

## Connect Stripe

Open **Settings → Connections → Stripe**. Enter the account’s secret key. Leave the webhook signing secret empty if Stripe sends no events. Connect the service and check the account ID on the service page.

## Receive payment and dispute events

1. In the Stripe Dashboard add `https://<webhook-host>/_external/stripe/events/` as a webhook endpoint.
2. Select `payment_intent.succeeded`, `payment_intent.payment_failed`, `charge.dispute.created` and `charge.dispute.closed`.
3. On the Druks card, paste the endpoint’s **Webhook signing secret** and save.

Druks checks signatures and rejects deliveries signed more than five minutes ago. It acknowledges other event types without publishing them.

[Stripe event fields](/events/stripe)
