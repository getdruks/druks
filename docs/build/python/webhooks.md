---
title: "Receive a webhook"
---

Put the webhook in `webhooks.py`. It checks the signature and publishes a typed event. Subscribers decide which workflows to start.

This example accepts `report.approved` at `/_external/night_watch/events/`. Configure the [app’s `webhook_secret`](/build/python/settings) to match the sender.

```python
from fastapi.responses import JSONResponse

from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from druks_night_watch.app import NightWatch

class ReportApproved(WebhookEvent):
    name = "report.approved"
    event_label = "Somebody approves a report"
    report_id: int
    approver: str

class NightWatchWebhook(Webhook):
    provider = "night_watch"
    category = "events"

    async def request_is_authentic(self) -> bool:
        verify_hmac_sha256(
            self.raw_body,
            self.request.headers.get("x-signature"),
            (await NightWatch.settings()).webhook_secret.get_secret_value(),
        )
        return True

    def get_action(self) -> str:
        return self.data["type"].replace(".", "_")

    async def on_report_approved(self) -> JSONResponse:
        await ReportApproved(
            report_id=self.data["report"]["id"], approver=self.data["approver"]
        ).publish()
        return JSONResponse({"accepted": True})
```

## Register events

Each event name must have one `WebhookEvent` class per installation. Reuse that class across webhooks. Druks rejects duplicates at import. The class validates the fields before `publish()` puts the event in the queue. The provider gets its answer, and then [the subscribers run](/build/python/events#when-subscribers-run) in the `worker`.

Write `event_label` as a short phrase that follows **When** in the editor. Without a label, Druks displays the event name. The [manifest checker](/build/check) validates [event templates](/build/yaml/events) against the declared fields.

## Identify the caller

A delivery that is a person's request, such as a ticket's status change, names
that person. Override `get_actor_id()` to return the provider's id for the person.
The default returns `None`. That means that the delivery is no person's request.
Druks finds the account under the authority that
`Authentication.get_authority()` of the webhook's service returns. The
authority is where that service's people sign in.

When a subscriber starts a workflow, Druks uses the actor’s account. A named actor without an account cannot start work in a team-restricted app. An unrestricted app can use the supplied `account_id` or the default account.

## Ignore a repeated delivery

Return a key from `get_delivery_key()` that is the same each time the provider
sends the delivery. Druks keeps the key for 30 days, in the transaction of the
handler. A second delivery of the key gets a success response and runs nothing,
even if [a subscriber failed](/fix/webhooks#a-subscriber-fails). When the handler
raises, Druks keeps no key, so the retry of the provider runs the handler again.
The default returns `None`, and Druks then runs the handler for each delivery.

[Find a service and its events](/services).
