import hashlib
import hmac
from datetime import UTC, datetime
from typing import ClassVar

from fastapi import HTTPException, status
from fastapi.responses import PlainTextResponse, Response

from druks.services import Service, ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from .client import MetaAccountsClient


class MessageEvent(WebhookEvent):
    """One shape on each network, so that an app answers each network with one workflow."""

    conversation_key: str
    message_id: str
    network: str
    account: str
    person: str
    direction: str
    author_is_bot: bool
    kind: str
    text: str
    sent_at: datetime
    live_post: str
    comment_id: str


class MetaEvents(Webhook):
    """The events that a Meta app sends for ``service``. Answers Meta's check of the address
    with the verify token of the card, and verifies the signature of Meta with the secret of
    the Meta app, which the card holds as ``app_secret``."""

    abstract = True
    service: ClassVar[type[Service]]
    app_secret: ClassVar[str] = "app_secret"

    async def respond_to_check(self) -> Response:
        # Meta checks the address each time that an operator saves it in the App Dashboard.
        query = self.request.query_params
        token = await self._get_secret("verify_token")
        if hmac.compare_digest(query.get("hub.verify_token", "").encode(), token.encode()):
            return PlainTextResponse(query.get("hub.challenge", ""))
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"The verify token is not the one of the {self.service.title} card. Give Meta the "
            "verify token of the card.",
        )

    async def request_is_authentic(self) -> bool:
        verify_hmac_sha256(
            self.raw_body,
            self.request.headers.get("x-hub-signature-256"),
            await self._get_secret(self.app_secret),
        )
        return True

    def get_delivery_key(self) -> str:
        # Meta sends no delivery id. A retry sends the same body, so its digest is the dedup key.
        return hashlib.sha256(self.raw_body).hexdigest()[:16]

    def get_action(self) -> str:
        return self.data["object"]

    async def publish_messages(
        self,
        entries: list[dict],
        network: str,
        event: type[MessageEvent],
        client: MetaAccountsClient,
    ) -> None:
        """Publish ``event`` for each message with a text in ``entries``, the entries of the
        accounts of the card. Meta sends the messages of Messenger and of Instagram in one
        shape."""
        messages = [
            (entry["id"], item)
            for entry in entries
            for item in entry.get("messaging", [])
            if "text" in item.get("message", {})
        ]
        # The client ID of the card is the ID of the Meta app.
        app_id = (await self.service.get()).identity["client_id"]
        for account, item in messages:
            message = item["message"]
            # Meta also sends each message that the account sends, as an echo.
            if message.get("is_echo"):
                direction, person = "out", item["recipient"]["id"]
                # The echo of a message in Messenger names the app that sent the message.
                # Meta documents no such field for a message in Instagram.
                is_from_the_app = str(message.get("app_id", "")) == app_id
                author_is_bot = is_from_the_app or await client.has_sent(message["mid"])
            else:
                direction, person, author_is_bot = "in", item["sender"]["id"], False
            await event(
                conversation_key=f"{network}:{account}:{person}",
                message_id=message["mid"],
                network=network,
                account=account,
                person=person,
                direction=direction,
                author_is_bot=author_is_bot,
                kind="dm",
                text=message["text"],
                sent_at=datetime.fromtimestamp(item["timestamp"] / 1000, UTC),
                live_post="",
                comment_id="",
            ).publish()

    async def _get_secret(self, name: str) -> str:
        try:
            row = await self.service.get()
        except ServiceNotConnectedError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
        if secret := row.secrets.get(name):
            return secret
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            f"The {self.service.title} card has no {name.replace('_', ' ')}. Paste it on the "
            "card in Settings → Connections → Services.",
        )
