from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response

from druks.services import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent, verify_hmac_sha256

from .services import Forgejo


class RepoPushed(WebhookEvent):
    name = "forgejo.repo_pushed"
    event_label = "Somebody pushes to a repository in Forgejo"
    # The full name of the repository, such as acme/skills.
    repo: str
    to_default_branch: bool


class ForgejoEvents(Webhook):
    """Verifies the signature that Forgejo makes with the secret of the webhook, then
    publishes each push as a normalized fact."""

    provider = "forgejo"
    category = "events"

    async def request_is_authentic(self) -> bool:
        try:
            secret = (await Forgejo.get()).secrets.get("webhook_secret", "")
        except ServiceNotConnectedError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Forgejo is not connected. Connect it in Settings → Connections → Services.",
            ) from error
        # Forgejo signs the body alone, in hex, with no prefix.
        verify_hmac_sha256(
            self.raw_body, self.request.headers.get("x-forgejo-signature"), secret, prefix=""
        )
        return True

    def get_delivery_key(self) -> str:
        # Forgejo names each delivery with its own id.
        return self.request.headers["x-forgejo-delivery"]

    def get_action(self) -> str:
        return self.request.headers["x-forgejo-event"]

    async def on_push(self) -> Response:
        repository = self.data["repository"]
        await RepoPushed(
            repo=repository["full_name"],
            to_default_branch=self.data["ref"] == f"refs/heads/{repository['default_branch']}",
        ).publish()
        return JSONResponse({"accepted": True})
