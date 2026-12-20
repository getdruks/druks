import hashlib
import hmac
from typing import ClassVar

from fastapi import HTTPException, status
from fastapi.responses import PlainTextResponse, Response

from druks.services import Service, ServiceNotConnectedError
from druks.webhooks import Webhook, verify_hmac_sha256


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
