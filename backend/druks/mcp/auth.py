import hashlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from cryptography.fernet import Fernet
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, OAuthProxy, TokenVerifier
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.oauth_proxy.models import HTTP_TIMEOUT_SECONDS
from fastmcp.server.auth.oauth_proxy.upstream import AsyncOAuth2Client, OAuthError
from key_value.aio.protocols import AsyncKeyValue
from key_value.aio.stores.redis import RedisStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from pydantic import ValidationError

from druks.mcp.exceptions import IdentityLookupError
from druks.mcp.schemas import Person
from druks.settings import get_settings


async def get_identity(token: str) -> Person:
    manager = get_settings().manager
    try:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS) as client:
            response = await client.post(
                manager.identity_endpoint,
                headers={"Authorization": f"Bearer {manager.token.get_secret_value()}"},
                data={"token": token},
            )
    except httpx2.HTTPError as error:
        raise IdentityLookupError("The identity endpoint did not answer.") from error
    if response.status_code != 200:
        raise IdentityLookupError(f"The identity endpoint answered {response.status_code}.")
    try:
        return Person.model_validate_json(response.content)
    except ValidationError as error:
        raise IdentityLookupError("The identity endpoint gave no id and name.") from error


class PersonSignIn(AsyncOAuth2Client):
    async def fetch_token(self, url: str, **params) -> dict:
        tokens = await super().fetch_token(url, **params)
        # FastMCP gives a token with no expires_in a lifetime of one year.
        if not tokens.get("expires_in"):
            raise OAuthError("access_denied", "The sign-in service gave a token with no expiry.")
        try:
            person = await get_identity(tokens["access_token"])
        except IdentityLookupError as error:
            raise OAuthError("access_denied", str(error)) from error
        tokens["druks_person"] = person.model_dump()
        return tokens


class PersonTokenVerifier(TokenVerifier):
    def __init__(self, storage: AsyncKeyValue) -> None:
        super().__init__()
        self.storage = storage

    async def verify_token(self, token: str) -> AccessToken:
        person = await self.storage.get(
            key=hashlib.sha256(token.encode()).hexdigest(), collection="mcp-people"
        )
        # A miss must stop verification before OAuthProxy tries an upstream refresh.
        if not person:
            raise IdentityLookupError("The MCP sign-in expired. Sign in again.")
        return AccessToken(
            token=token,
            client_id=person["id"],
            subject=person["id"],
            scopes=[],
            claims={"person": person, "allowed_tools": []},
        )


class SignInProxy(OAuthProxy):
    def __init__(self) -> None:
        settings = get_settings()
        manager = settings.manager
        secrets_key = settings.secrets_key.get_secret_value()
        self.redis = RedisStore(url=settings.redis_url.get_secret_value())
        # FastMCP encrypts only the store that it makes itself.
        self.storage = FernetEncryptionWrapper(
            key_value=self.redis,
            fernet=Fernet(
                derive_jwt_key(high_entropy_material=secrets_key, salt="druks-mcp-sign-in")
            ),
            raise_on_decryption_error=False,
        )
        super().__init__(
            upstream_authorization_endpoint=manager.authorization_endpoint,
            upstream_token_endpoint=manager.token_endpoint,
            upstream_client_id=manager.audience,
            upstream_client_secret=manager.token.get_secret_value(),
            token_endpoint_auth_method="client_secret_post",
            forward_pkce=True,
            token_verifier=PersonTokenVerifier(self.storage),
            base_url=f"{settings.urls.webhook_base}/mcp",
            resource_base_url=settings.urls.webhook_base,
            client_storage=self.storage,
            jwt_signing_key=secrets_key,
        )

    @asynccontextmanager
    async def lifespan(self, server: FastMCP) -> AsyncIterator[None]:
        async with self.redis:
            yield

    def _create_upstream_oauth_client(self) -> PersonSignIn:
        manager = get_settings().manager
        return PersonSignIn(
            client_id=manager.audience,
            client_secret=manager.token.get_secret_value(),
            token_endpoint_auth_method="client_secret_post",
            timeout=HTTP_TIMEOUT_SECONDS,
        )

    async def _extract_upstream_claims(self, idp_tokens: dict) -> dict:
        person = idp_tokens["druks_person"]
        await self.storage.put(
            key=hashlib.sha256(idp_tokens["access_token"].encode()).hexdigest(),
            collection="mcp-people",
            value=person,
            # The person's access ends with the sign-in service's token.
            ttl=idp_tokens["expires_at"] - time.time(),
        )
        return person
