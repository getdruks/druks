---
title: "Stripe events"
---

[Configure the Stripe webhook](/services/stripe). Each event includes `event_id`, `amount`, `currency` and `is_live`. The amount uses the smallest currency unit, such as cents for USD. `is_live` is false in test mode.

| Event | Additional fields |
| --- | --- |
| `stripe.payment_succeeded` | `payment_id`, `customer_id` |
| `stripe.payment_failed` | Same payment fields, plus `failure_code` and `failure_message` |
| `stripe.dispute_closed` | `dispute_id`, `charge_id`, `payment_id`, `reason`, `status` |
| `stripe.dispute_created` | Same dispute fields, plus `evidence_due_at` (deadline to submit evidence) |

Missing customer IDs, dispute payment IDs, payment error details and evidence deadlines are null.
