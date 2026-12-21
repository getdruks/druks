import re

from pydantic import BaseModel, Field, field_validator

from druks.services import OauthExchangeError, Service, auth
from druks.services.oauth import fetch_identity

from .client import SalesforceClient


class Salesforce(Service):
    """The installation's Salesforce org, as each person who logs in through the external client
    app of the org. A sign-in acts as its Salesforce user, with the scopes that the apps of the
    installation ask for."""

    description = (
        "An external client app of your Salesforce org, a production org or a sandbox, that "
        "people log in through. A Salesforce admin creates it in Setup: External Client App "
        "Manager, then New External Client App. Enable OAuth, add the callback URL: the address "
        "of this dashboard, then /api/oauth/callback, and select the OAuth scopes api, "
        "refresh_token, openid, profile and email. Paste the My Domain name of the org, the "
        "Consumer Key as the client ID, and the Consumer Secret as the client secret here. Each "
        "person then logs in to Salesforce in Settings, and Druks reads and changes what that "
        "person can reach."
    )
    host = "{my_domain}.my.salesforce.com"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        my_domain: str = Field(
            title="My Domain",
            description=(
                "Such as acme, the first part of https://acme.my.salesforce.com, or "
                "acme--uat.sandbox for the sandbox https://acme--uat.sandbox.my.salesforce.com."
            ),
        )

        @field_validator("my_domain")
        @classmethod
        def check_my_domain(cls, my_domain: str) -> str:
            # Each call sends the access token to this host, so the value is the My Domain name
            # of a production org, or that name, --, the name of a sandbox and .sandbox, with no
            # other dot, slash or port.
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*(--[a-z0-9]+\.sandbox)?", my_domain):
                raise ValueError(
                    "The My Domain must be only the first part of the address of your org, such "
                    "as acme in https://acme.my.salesforce.com, or acme--uat.sandbox in "
                    "https://acme--uat.sandbox.my.salesforce.com."
                )
            return my_domain

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint=(
                "https://{my_domain}.my.salesforce.com/services/oauth2/authorize"
            ),
            token_endpoint="https://{my_domain}.my.salesforce.com/services/oauth2/token",
            identity_endpoint="https://{my_domain}.my.salesforce.com/services/oauth2/userinfo",
            # With refresh_token, the code exchange gives a refresh token, so Druks gets a new
            # access token when one expires. The userinfo needs openid, profile and email.
            identity_scopes=("refresh_token", "openid", "profile", "email"),
            identity_key="user_id",
            # Each call of the client needs api.
            access={"api": ("api",)},
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The Salesforce user of the sign-in, from the userinfo of the org of the card. The
            org answers only an access token of its own, so the read checks that the sign-in is
            in the org of the card."""
            row = await cls.service.get()
            endpoint = cls.sign_in.identity_endpoint.format(**row.identity)
            user = await fetch_identity(endpoint, access_token)
            if not user.get("user_id"):
                raise OauthExchangeError(
                    cls.service.slug, f"Druks read no user from {endpoint}", context={}
                )
            return {key: user[key] for key in ("user_id", "organization_id", "email", "name")}

    @classmethod
    async def get_client(cls, connection) -> SalesforceClient:
        """The Salesforce calls of the sign-in ``connection``, as its Salesforce user, at the My
        Domain of the card."""
        row = await cls.get()
        return SalesforceClient(row.identity["my_domain"], await connection.get_access_token())
