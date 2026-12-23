from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, auth

from .client import CalComClient


class CalCom(Service):
    """The installation's Cal.com account. Its API key acts as the person who created it, on
    each event type and booking that the person can manage."""

    title = "Cal.com"
    description = "Books, moves and cancels meetings in Cal.com."
    docs = "https://docs.druks.ai/services/cal-com#connect-an-api-key"
    host = "api.cal.com"
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook secret",
            description=(
                "The secret of the Cal.com webhook that sends bookings to "
                "/_external/cal_com/events/ of Druks. Leave it empty when Cal.com sends none."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username and the email of the account of the API key, from ``GET /v2/me``."""
        client = CalComClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            account = await client.request("GET", "/v2/me")
        return {"username": account["username"], "email": account["email"]}

    @classmethod
    async def get_client(cls) -> CalComClient:
        """The Cal.com calls of the API key that the card holds."""
        return CalComClient(cls.host, (await cls.get()).secrets["api_key"])
