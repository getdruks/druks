import logging
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, field_validator

from druks.services import Service, auth
from druks.services.exceptions import OauthExchangeError, ServiceConnectError

logger = logging.getLogger(__name__)

GRAPH_SCOPE_PREFIX = "https://graph.microsoft.com/"


class MicrosoftOauth(Service):
    """An Entra app registration that the people of one tenant sign in through to Microsoft
    Graph. Each Microsoft service keeps its own card and its own app registration, because
    Entra puts each permission that a person consented to into each token."""

    abstract = True

    class Settings(BaseModel):
        tenant_id: str = Field(
            title="Directory (tenant) ID",
            description=(
                "Microsoft Entra admin center → App registrations → your app → Overview → "
                "Directory (tenant) ID. It is the ID of the tenant of your organization, "
                "not common, organizations or consumers."
            ),
        )

        @field_validator("tenant_id")
        @classmethod
        def check_tenant_id(cls, value: str) -> str:
            return str(UUID(value))

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint=(
                "https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/authorize"
            ),
            token_endpoint="https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token",
            # One person can sign in a second mailbox, so Entra asks which account.
            extra_authorize_params={"prompt": "select_account"},
            identity_endpoint="https://graph.microsoft.com/v1.0/me",
            identity_scopes=("offline_access", "User.Read"),
            identity_key="id",
            supports_narrow_tokens=False,
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The user that Graph's ``/me`` gives: the object id, the mailbox address, and
            the name."""
            user = await super().get_identity(access_token)
            if not user.get("id"):
                raise OauthExchangeError(
                    cls.service.slug,
                    "Microsoft Graph did not give the signed-in user; add the delegated "
                    "permission User.Read to the app registration",
                    context={},
                )
            return {
                "id": user["id"],
                "email": user.get("mail") or user.get("userPrincipalName"),
                "name": user.get("displayName"),
            }

        @classmethod
        def read_grant(cls, tokens: dict) -> dict:
            """The grant, with each Graph scope in the spelling that the service declares."""
            grant = super().read_grant(tokens)
            client = cls.get_client()
            declared = {
                scope.lower(): scope
                for scopes in (client.identity_scopes, *client.access.values())
                for scope in scopes
            }
            grant["scopes"] = [
                declared.get(scope.lower().removeprefix(GRAPH_SCOPE_PREFIX), scope)
                for scope in grant["scopes"]
            ]
            return grant

        @classmethod
        def is_grant_revoked(cls, response) -> bool:
            # Only a new sign-in serves a grant that Entra answers with interaction_required.
            return response.status_code != 200 and response.json().get("error") in (
                "invalid_grant",
                "interaction_required",
            )

    @classmethod
    async def request_app_token(
        cls, *, tenant_id: str, client_id: str, client_secret: str, scope: str
    ) -> httpx.Response:
        """Entra's answer to the app registration that asks for a token of its own for
        ``scope``, with no person."""
        async with httpx.AsyncClient() as http:
            return await http.post(
                cls.Authentication.sign_in.token_endpoint.format(tenant_id=tenant_id),
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": scope,
                },
            )

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Nothing to store. Entra gives an app-only Graph token only for the tenant ID, the
        client ID and the client secret of one app registration, so the card refuses a paste
        that a sign-in would fail with."""
        try:
            response = await cls.request_app_token(
                tenant_id=settings.tenant_id,
                client_id=settings.client_id,
                client_secret=settings.client_secret.get_secret_value(),
                scope=f"{GRAPH_SCOPE_PREFIX}.default",
            )
            # Entra refuses a wrong tenant, client ID or secret with 400 or 401. Any other
            # failure, such as a 429 or a 503, is Entra's own, and a new try can pass.
            if response.status_code not in (400, 401):
                response.raise_for_status()
        except httpx.HTTPError as error:
            logger.warning("Druks could not reach Microsoft Entra: %s", type(error).__name__)
            raise ServiceConnectError(
                "Druks could not reach Microsoft Entra. Try again."
            ) from error
        if response.is_error:
            raise ServiceConnectError(
                "Microsoft Entra did not accept the Directory (tenant) ID, the Client ID and "
                "the Client secret. Copy the two IDs from the Overview page of the app "
                "registration. Paste the Value of the client secret, not its Secret ID."
            )
        return {}
