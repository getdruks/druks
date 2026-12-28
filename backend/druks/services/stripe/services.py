import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service
from druks.services.exceptions import ServiceConnectError, ServiceStoppedError


class Stripe(Service):
    slug = "stripe"
    description = "Takes one-time payments for a site whose brief needs them."
    docs = "https://docs.druks.ai/services/stripe#connect-stripe"
    host = "api.stripe.com"
    required = False

    class Settings(BaseModel):
        secret_key: SecretStr = Field(
            title="Secret key",
            description="A Stripe secret key for the account that should receive the payment.",
        )
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook signing secret",
            description=(
                "The signing secret of the Stripe endpoint that sends events to "
                "/_external/stripe/events/ of Druks. Leave it empty when Stripe sends none."
            ),
        )

    @classmethod
    async def verify(cls, settings: Settings) -> dict[str, str]:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(
                    f"https://{cls.host}/v1/account",
                    auth=(settings.secret_key.get_secret_value(), ""),
                )
        except httpx.HTTPError as error:
            raise ServiceConnectError("Druks could not reach Stripe.") from error
        if response.status_code == 401:
            raise ServiceStoppedError("Stripe did not accept this secret key.")
        if response.status_code >= 400:
            raise ServiceConnectError("Stripe did not accept this secret key.")
        return {"account_id": response.json()["id"]}
