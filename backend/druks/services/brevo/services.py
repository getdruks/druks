from pydantic import BaseModel

from druks.services import Service, auth

from .client import BrevoClient


class Brevo(Service):
    """The installation's Brevo account. Its API key acts on the whole account, with each
    permission of the key."""

    description = "Sends email and keeps contacts in your Brevo account."
    docs = "https://docs.druks.ai/services/brevo#connect-an-api-key"
    host = "api.brevo.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="api-key")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the company and the login email of the account, from
        ``GET /v3/account``."""
        client = BrevoClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            account = await client.request("GET", "/v3/account")
        return {"company_name": account["companyName"], "email": account["email"]}

    @classmethod
    async def get_client(cls) -> BrevoClient:
        """The Brevo calls of the API key that the card holds."""
        return BrevoClient(cls.host, (await cls.get()).secrets["api_key"])
