from pydantic import BaseModel, Field, SecretStr, field_validator

from druks.services import Service, auth

from .client import TypeformClient

# The hosts of Typeform's API. An account of Typeform's EU Responses Data Center keeps its
# responses at one of the two EU hosts. The Responses API finds none of them at another host.
API_HOSTS = ("api.typeform.com", "api.eu.typeform.com", "api.typeform.eu")


class Typeform(Service):
    """The installation's Typeform user. Its personal access token acts as that user, with
    each scope of the token."""

    # No host: an account of Typeform's EU Responses Data Center has a host of its own.
    description = (
        "A personal access token of a Typeform user. In Typeform, click Account in the menu "
        "next to your name, then Personal tokens, then Generate a new token. Select the scope "
        "accounts:read, which Druks checks the token with, and the scopes that your apps "
        "need: forms:read, responses:read and webhooks:write. Paste the token as the API key "
        "here, and make up a webhook signing secret, such as the output of "
        "`openssl rand -hex 32`. Change the API host only when your account keeps its "
        "responses in Typeform's EU Responses Data Center."
    )
    required = False

    class Settings(BaseModel):
        api_host: str = Field(
            default="api.typeform.com",
            title="API host",
            description=(
                "api.typeform.com, unless your account keeps its responses in Typeform's EU "
                "Responses Data Center. Then api.eu.typeform.com or api.typeform.eu: ask your "
                "Customer Success Manager at Typeform which one."
            ),
        )
        webhook_secret: SecretStr = Field(
            title="Webhook signing secret",
            description=(
                "A secret that you make up. Druks gives it to each webhook that an app adds "
                "to a form, and refuses each delivery to /_external/typeform/events/ that it "
                "did not sign."
            ),
        )

        @field_validator("api_host")
        @classmethod
        def _host_of_typeform(cls, api_host: str) -> str:
            # Each call sends the token to this host, so it is one of the hosts of Typeform.
            if api_host not in API_HOSTS:
                raise ValueError(f"The API host must be one of {', '.join(API_HOSTS)}.")
            return api_host

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The alias and the email of the Typeform account of the token, from ``GET /me`` at
        the API host of the card."""
        client = TypeformClient(
            settings.api_host,
            settings.api_key.get_secret_value(),
            settings.webhook_secret.get_secret_value(),
        )
        with client.connecting():
            account = await client.request("GET", "/me")
        return {"alias": account["alias"], "email": account["email"]}

    @classmethod
    async def get_client(cls) -> TypeformClient:
        """The Typeform calls of the personal access token that the card holds, at the API
        host of the card."""
        card = await cls.get()
        return TypeformClient(
            card.identity["api_host"], card.secrets["api_key"], card.secrets["webhook_secret"]
        )
