from pydantic import BaseModel

from druks.services import Service, auth

from .client import PostmarkClient


class Postmark(Service):
    """The installation's Postmark server. Its server API token sends email through each
    message stream of the server, and makes each other call of the server."""

    description = "Sends email through Postmark."
    docs = "https://docs.druks.ai/services/postmark#connect-a-server-api-token"
    host = "api.postmarkapp.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="x-postmark-server-token")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the server of the token, and its delivery type, ``Live`` or
        ``Sandbox``, from ``GET /server``."""
        client = PostmarkClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            server = await client.request("GET", "/server")
        # The answer also lists the API tokens of the server, and the card keeps none of them.
        return {"server_name": server["Name"], "delivery_type": server["DeliveryType"]}

    @classmethod
    async def get_client(cls) -> PostmarkClient:
        """The Postmark calls of the server API token that the card holds."""
        return PostmarkClient(cls.host, (await cls.get()).secrets["api_key"])
