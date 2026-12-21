import base64
import re

from pydantic import BaseModel, Field, field_validator

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import WordpressClient


class Wordpress(Service):
    """The installation's WordPress site, as one user. Its application password acts as the
    user, with the capabilities of the role of the user."""

    title = "WordPress"
    description = (
        "An application password of a user of your WordPress site. The site must serve its "
        "REST API over HTTPS. In wp-admin, open Users, edit the user that your apps act as, and "
        "add an application password under Application Passwords. Give the user the Author "
        "role, the narrowest role that can upload media and publish posts. Druks reads the user "
        "of the password to check it. Paste the application password as the API key here."
    )
    host = "{domain}"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        domain: str = Field(
            title="Domain", description="The domain of the site, such as blog.example.com."
        )
        username: str = Field(
            title="Username",
            description="The login name of the user that owns the application password.",
        )

        @field_validator("domain")
        @classmethod
        def _host_name(cls, domain: str) -> str:
            # Each call goes to https://<domain>/wp-json/, and a box sends the password only to
            # this host, so the value is a host name with no scheme, path or port.
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain):
                raise ValueError(
                    "The domain must be a host name, such as blog.example.com, with no "
                    "https://, path or port."
                )
            return domain

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            credentials = f"{login.identity['username']}:{login.secrets['api_key']}"
            return f"Basic {base64.b64encode(credentials.encode()).decode()}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The display name and the roles of the user of the application password, from
        ``GET /wp/v2/users/me``."""
        client = WordpressClient(
            settings.domain, settings.username, settings.api_key.get_secret_value()
        )
        with client.connecting():
            user = await client.request("GET", "/wp/v2/users/me", params={"context": "edit"})
        return {"display_name": user["name"], "roles": ", ".join(user["roles"])}

    @classmethod
    async def get_client(cls) -> WordpressClient:
        """The REST API of the site, as the user of the application password that the card
        holds."""
        card = await cls.get()
        return WordpressClient(
            card.identity["domain"], card.identity["username"], card.secrets["api_key"]
        )
