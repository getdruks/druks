"""The webhooks of an app server in web. Core keeps the claim of each delivery, and the app
server has the code."""

import base64
import json

from fastapi import HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from druks.accounts.context import current_delivery
from druks.apps import App
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied
from druks.user_settings.models import SettingsOverride
from druks.webhooks import Webhook
from druks.webhooks.deliveries import release_delivery

from .routes import describe_http_request, do_actions_and_respond, send_or_refuse


def declare_webhook(app: type[App], webhook: dict) -> None:
    """Make the Webhook class of ``webhook``, which the manifest of an app server gives for
    ``app``."""
    module, _, name = webhook["name"].rpartition(".")
    # With the name that it has in the app server, two webhooks for one path match in the same
    # order.
    type(
        name,
        (AppServerWebhook,),
        {
            "__module__": module,
            "app": app,
            "webhook_name": webhook["name"],
            "provider": webhook["provider"],
            "path": webhook["path"],
        },
    )


class AppServerWebhook(Webhook):
    abstract = True
    app: type[App]
    # The webhook in the registry of the app server.
    webhook_name: str

    async def respond(self, session: AsyncSession) -> Response:
        self.raw_body = await self.request.body()
        answer = await self._ask_app_server("delivery")
        if answer["status"] != status.HTTP_200_OK:
            return await do_actions_and_respond(answer)
        self.delivery = json.loads(base64.b64decode(answer["body"]))
        return await super().respond(session)

    async def request_is_authentic(self) -> bool:
        if refusal := self.delivery.get("refusal"):
            raise HTTPException(**refusal)
        return self.delivery["is_authentic"]

    def get_delivery_key(self) -> str | None:
        return self.delivery["key"]

    def get_actor_id(self) -> str | None:
        return self.delivery["actor_id"]

    async def on_duplicate(self) -> Response:
        return await do_actions_and_respond(await self._ask_app_server("duplicate"))

    async def respond_to_check(self) -> Response:
        return await do_actions_and_respond(await self._ask_app_server("address_check"))

    async def _handle(self) -> Response:
        answer = await self._ask_app_server("handler")
        if not answer["is_handled"]:
            # The app server saved nothing, and the handler runs again when the sender tries again.
            await release_delivery(self.provider or self.path, self.get_delivery_key())
        try:
            return await do_actions_and_respond(answer)
        except HTTPException as error:
            # The app server saved the writes, and core refused what they start.
            raise PermissionDenied(error.detail) from error

    async def _ask_app_server(self, question: str) -> dict:
        """The answer of the app server to ``question``, which a ``WebhookRequest`` ``asks``."""
        delivery = current_delivery.get()
        async with step_session() as session:
            overrides = await SettingsOverride.get_app_overrides(session, self.app.name)
        # The app server finds the answer that it saved for a delivery by this id.
        request_id = (
            f"{delivery.provider}:{delivery.key}" if delivery and delivery.key else str(uuid7())
        )
        request = {
            "id": request_id,
            "app": self.app.name,
            # The app server checks the signature with the headers, so it gets each one.
            **describe_http_request(self.request, self.raw_body, self.request.headers.items()),
            "account_id": None,
            "overrides": overrides,
            "refuses_starts": False,
            "caller": {"conversation_id": None, "schedule_id": None, "schedule_item": None},
            "asks": question,
            "webhook": self.webhook_name,
            "path_values": self.kwargs,
            "is_managed": self._is_managed(),
            "delivery": delivery._asdict() if delivery else None,
        }
        return await send_or_refuse(self.app.app_server.send_webhook_request, self.app, request)
