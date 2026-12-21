import base64

from pydantic import BaseModel, Field

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import DataforseoClient


class Dataforseo(Service):
    """The installation's DataForSEO API login and API password. DataForSEO takes them for each
    of its APIs, and each paid request spends the balance of the account."""

    title = "DataForSEO"
    description = (
        "The API login and API password of a DataForSEO account. In the DataForSEO dashboard, "
        "open [API Access](https://app.dataforseo.com/api-access), and copy both. The API key "
        "is the API password, not the password of the account. Each paid request spends the "
        "balance of the account. Druks reads the user data of the account to check them, and "
        "DataForSEO does not charge for it."
    )
    host = "api.dataforseo.com"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        login: str = Field(
            title="API login",
            description="The API login on API Access in the DataForSEO dashboard.",
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            credentials = f"{login.identity['login']}:{login.secrets['api_key']}"
            return f"Basic {base64.b64encode(credentials.encode()).decode()}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the API login and the API password with ``GET /v3/appendix/user_data``, which
        DataForSEO does not charge for. The card shows no fact beyond the API login."""
        client = DataforseoClient(cls.host, settings.login, settings.api_key.get_secret_value())
        with client.connecting():
            await client.request("GET", "/v3/appendix/user_data")
        return {}

    @classmethod
    async def get_client(cls) -> DataforseoClient:
        """The DataForSEO calls of the API login and API password that the card holds."""
        card = await cls.get()
        return DataforseoClient(cls.host, card.identity["login"], card.secrets["api_key"])
