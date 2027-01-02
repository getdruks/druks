import asyncio
import base64
import functools
import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from dbos import StepOptions
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from druks.catalog import Catalog
from druks.database import get_session
from druks.durable import engine
from druks.durable.engine import step_session
from druks.exceptions import LockHeldError
from druks.locks import lock
from druks.notifications import outbox
from druks.notifications.datastructures import LoginNoticeReason
from druks.redis import get_client
from druks.registry import service_registry
from druks.secrets.constants import REVOKE_GRANT_WORKFLOW, TOKEN_MIN_TTL_SECONDS
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret

from .constants import (
    OAUTH_CONNECT_STATE_TTL_SECONDS,
    OAUTH_MINT_WAIT_ATTEMPTS,
    OAUTH_MINT_WAIT_INTERVAL_SECONDS,
    SIGNED_OUT_MESSAGE,
)
from .exceptions import (
    OauthExchangeError,
    OauthRefreshError,
    OauthRevokeError,
    SignedOutError,
)


def _http() -> httpx.AsyncClient:
    # One construction point so a suite can swap in a MockTransport client.
    return httpx.AsyncClient(timeout=30.0, follow_redirects=True)


def is_grant_revoked(response: httpx.Response) -> bool:
    """Whether a token endpoint's answer says the provider revoked the grant, as RFC
    6749 reports it. A service overrides its own method for a provider that differs."""
    return response.status_code != 200 and response.json().get("error") == "invalid_grant"


async def post_token(
    http: httpx.AsyncClient,
    token_endpoint: str,
    data: dict,
    *,
    client_id: str,
    client_secret: str,
    basic_auth: bool,
    headers: dict[str, str],
) -> httpx.Response:
    """The token endpoint's answer to ``data``, a form of RFC 6749: a code exchange, a
    refresh, or a revocation. A service overrides ``Authentication.post_token`` for a
    provider that takes another request."""
    # RFC 6749 answers in JSON, but GitHub answers in form encoding unless asked.
    headers = {"Accept": "application/json", **headers}
    # RFC 6749: HTTP Basic keeps the client credentials out of the form body.
    if basic_auth:
        return await http.post(
            token_endpoint,
            data=data,
            headers=headers,
            auth=(client_id, client_secret),
            # The request carries the client's credentials, so a redirect is an answer,
            # never a new place to send them.
            follow_redirects=False,
        )
    data["client_id"] = client_id
    if client_secret:
        data["client_secret"] = client_secret
    return await http.post(token_endpoint, data=data, headers=headers, follow_redirects=False)


class OauthClient:
    """One provider's OAuth 2.0 authorization-code flow with PKCE, and a refresh
    that is safe when the provider rotates refresh tokens. Use it for a provider
    with fixed endpoints and a pre-registered client::

        client = OauthClient(
            provider="acme",
            authorization_endpoint="https://acme.example/oauth/authorize",
            token_endpoint="https://acme.example/oauth/token",
            client_id=..., client_secret=...,
            basic_auth=True,
        )

    ``begin_connect`` returns the consent URL. ``complete_connect`` consumes the
    callback's single-use state and exchanges the code. The caller stores the
    grant in the vault and passes it to ``get_access_token``. A ``Service`` with
    declared OAuth endpoints returns a configured client from
    ``get_oauth_client()``. Construct a client directly only when no service
    holds the client credentials.

    The kept token and the refresh lock key on the connection id. All clients
    for one provider share them, also across a rolling deploy. The consent stash
    pins the endpoints and the client at begin time, so a configuration change
    during a consent cannot break its exchange.

    ``basic_auth`` sends the client credentials with HTTP Basic, else in the form
    body. ``extra_token_params`` go into the code exchange and the refresh, for
    example RFC 8707's ``resource``. ``extra_authorize_params`` go into every
    consent query, for example Google's ``access_type=offline`` and
    ``prompt=consent``. Each ``begin_connect`` asks for its own scopes.
    ``is_grant_revoked`` reads the token endpoint's answer to a refresh.
    ``post_token`` posts a refresh, for a provider whose token endpoint takes another
    request than RFC 6749.
    ``supports_narrow_tokens`` False says that the provider puts each scope of the
    grant into each token, as Microsoft does.

    ``revocation_endpoint`` is where the provider revokes a grant (RFC 7009).
    ``revoke_grant`` posts a refresh token there.

    ``token_headers`` go on every token request, ``state_prefix`` begins every
    state, and ``redirect_uri`` fixes the callback; empty, the caller chooses it.
    """

    def __init__(
        self,
        *,
        provider: str,
        authorization_endpoint: str = "",
        token_endpoint: str = "",
        revocation_endpoint: str = "",
        client_id: str = "",
        client_secret: str = "",
        basic_auth: bool = False,
        extra_token_params: dict[str, str] | None = None,
        extra_authorize_params: dict[str, str] | None = None,
        token_headers: dict[str, str] | None = None,
        state_prefix: str = "",
        redirect_uri: str = "",
        mint_wait_interval_seconds: float = OAUTH_MINT_WAIT_INTERVAL_SECONDS,
        mint_wait_attempts: int = OAUTH_MINT_WAIT_ATTEMPTS,
        is_grant_revoked: Callable[[httpx.Response], bool] = is_grant_revoked,
        post_token: Callable[..., Awaitable[httpx.Response]] = post_token,
        supports_narrow_tokens: bool = True,
    ) -> None:
        self.provider = provider
        self.authorization_endpoint = authorization_endpoint
        self.token_endpoint = token_endpoint
        self.revocation_endpoint = revocation_endpoint
        self.client_id = client_id
        self.client_secret = client_secret
        self.basic_auth = basic_auth
        self.extra_token_params = dict(extra_token_params or {})
        self.extra_authorize_params = dict(extra_authorize_params or {})
        self.token_headers = dict(token_headers or {})
        self.state_prefix = state_prefix
        self.redirect_uri = redirect_uri
        self.mint_wait_interval_seconds = mint_wait_interval_seconds
        self.mint_wait_attempts = mint_wait_attempts
        self.is_grant_revoked = is_grant_revoked
        self.post_token = post_token
        self.supports_narrow_tokens = supports_narrow_tokens

    async def begin_connect(
        self,
        *,
        redirect_uri: str,
        scopes: tuple[str, ...] = (),
        consent_query: dict[str, str] | None = None,
        context: dict | None = None,
        extra_authorize_params: dict[str, str] | None = None,
        extra_token_params: dict[str, str] | None = None,
        authorization_endpoint: str = "",
    ) -> str:
        """Stash the pending exchange in Redis under a new single-use state, and
        return the consent URL. ``consent_query`` is the query that asks for ``scopes``,
        when the provider names them otherwise than RFC 6749's ``scope``. ``context``
        comes back from ``complete_connect``. ``extra_authorize_params`` and
        ``extra_token_params`` override the client's declared ones on the same key.
        ``authorization_endpoint`` is another provider page that starts the same flow,
        such as GitHub's install page. Nothing durable is written, so an abandoned
        consent expires."""
        state = self.state_prefix + secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        pending = {
            **(context or {}),
            "provider": self.provider,
            "scopes": list(scopes),
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "token_endpoint": self.token_endpoint,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "basic_auth": self.basic_auth,
            "extra_token_params": {**self.extra_token_params, **(extra_token_params or {})},
            "token_headers": self.token_headers,
        }
        await get_client().set(
            f"oauth:connect:{state}",
            json.dumps(pending),
            ex=OAUTH_CONNECT_STATE_TTL_SECONDS,
        )
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if scopes:
            query.update(consent_query or {"scope": " ".join(scopes)})
        query.update({**self.extra_authorize_params, **(extra_authorize_params or {})})
        endpoint = authorization_endpoint or self.authorization_endpoint
        # An endpoint can have a query of its own, as TikTok's names the app in it.
        separator = "&" if "?" in endpoint else "?"
        return f"{endpoint}{separator}{urlencode(query)}"

    async def get_access_token(
        self,
        session: AsyncSession,
        *,
        connection: VaultSecret,
        scopes: tuple[str, ...] = (),
        min_ttl_seconds: float = TOKEN_MIN_TTL_SECONDS,
    ) -> tuple[str, datetime | None]:
        """The access token for one grant, and its expiry. The vault keeps the token
        and serves it while it has more than ``min_ttl_seconds`` left. Else Redis elects one
        refresher per connection and scope set, because two concurrent refreshes
        can trip the provider's reuse detection and revoke the grant. Other callers
        wait for the token it keeps, then raise. The expiry is the provider's
        ``expires_in`` from now, one hour when it gives none, or None for a token
        without a lifetime.

        ``scopes`` asks for a token narrower than the grant (RFC 6749 section 6),
        for a token that goes to untrusted compute. They must be a subset of the
        granted scopes. A client that cannot narrow checks them, then serves the
        token of the whole grant.

        ``min_ttl_seconds`` is how long the token must stay valid: the length of the
        run that holds it, such as an agent run on a box. A provider whose tokens last
        less serves a fresh one, with a warning."""
        if connection.revoked_at:
            raise SignedOutError(
                self.provider, "the connection is revoked; sign in again to restore it"
            )
        requested_scopes = tuple(sorted(scopes))
        granted_scopes = set(connection.scopes or [])
        if requested_scopes and not set(requested_scopes) <= granted_scopes:
            missing = ", ".join(sorted(set(requested_scopes) - granted_scopes))
            raise OauthRefreshError(
                self.provider, f"the connection does not grant scope(s) {missing}"
            )
        if not self.supports_narrow_tokens:
            requested_scopes = ()
        # The id of the grant alone keys its kept tokens, so the row can revoke them.
        parts = [connection.id]
        lock_key = f"{self.provider}:refresh_lock:{connection.id}"
        if requested_scopes:
            # A down-scoped token must never serve a full-scope caller, or the reverse.
            scope_hash = hashlib.sha256(" ".join(requested_scopes).encode()).hexdigest()[:16]
            parts.append(scope_hash)
            lock_key += f":{scope_hash}"
        audience = Audience.oauth(*parts)
        refresh_lock = AsyncExitStack()
        for _ in range(self.mint_wait_attempts):
            if kept_token := await VaultSecret.get_token(
                session, audience, min_ttl_seconds=min_ttl_seconds
            ):
                return kept_token
            try:
                await refresh_lock.enter_async_context(lock(lock_key, blocking=False))
            except LockHeldError:
                await asyncio.sleep(self.mint_wait_interval_seconds)
            else:
                break
        else:
            raise OauthRefreshError(
                self.provider, "timed out waiting for a concurrent refresh to finish"
            )
        async with refresh_lock:
            return await VaultSecret.get_or_mint_token(
                session,
                audience,
                on_miss=functools.partial(self._refresh, session, connection, requested_scopes),
                min_ttl_seconds=min_ttl_seconds,
            )

    async def exchange_access_token(
        self, connection: VaultSecret, endpoint: str, **fields: object
    ) -> dict:
        """Give the access token of a sign-in and ``fields`` to an endpoint of the
        provider that takes the credentials of the client. Returns the JSON answer. The
        caller knows what a refusal means, so an ``httpx.HTTPStatusError`` leaves as it
        is."""
        token, _ = await self.get_access_token(connection.session, connection=connection)
        auth = None
        if self.client_secret:
            auth = (self.client_id, self.client_secret)
        async with _http() as http:
            response = await http.post(
                endpoint,
                json={"access_token": token, **fields},
                headers=self.token_headers,
                auth=auth,
                follow_redirects=False,
            )
        response.raise_for_status()
        return response.json()

    async def _refresh(
        self, session: AsyncSession, connection: VaultSecret, requested_scopes: tuple[str, ...]
    ) -> tuple[str, datetime | None]:
        """A fresh access token from the grant, and its expiry. A grant without a
        refresh token is one access token that never expires."""
        grant = await connection.get_grant()
        if not grant["refresh_token"]:
            return grant["access_token"], None
        data = {
            "grant_type": "refresh_token",
            "refresh_token": grant["refresh_token"],
            **self.extra_token_params,
        }
        if requested_scopes:
            data["scope"] = " ".join(requested_scopes)
        async with _http() as http:
            try:
                response = await self.post_token(
                    http,
                    self.token_endpoint,
                    data,
                    client_id=self.client_id,
                    client_secret=self.client_secret,
                    basic_auth=self.basic_auth,
                    headers=self.token_headers,
                )
            except httpx.HTTPError as error:
                raise OauthRefreshError(self.provider, str(error)) from error
        try:
            tokens = response.json()
        except ValueError:
            tokens = None
        if not isinstance(tokens, dict):
            if response.is_success:
                raise OauthRefreshError(self.provider, "the token endpoint returned malformed JSON")
            tokens = {}
        elif self.is_grant_revoked(response):
            # Presenting the grant again can never succeed. The revoke commits on
            # its own: the caller's step session rolls back when this error propagates.
            async with get_session(session.bind) as own:
                revoked_row = await own.get(VaultSecret, connection.id)
                # A refresh for other scopes can end the row first, and it tells the person.
                is_first = await revoked_row.revoke("invalid_grant")
                is_sign_in = revoked_row.audience == Audience.service(self.provider)
                service = (await Catalog.current(own)).get_service(self.provider)
                if is_first and is_sign_in and revoked_row.account_id and service:
                    login = service.auth.get_login(revoked_row.identity)
                    await outbox.notify_account(
                        own,
                        revoked_row.account_id,
                        reason=LoginNoticeReason.SERVICE_SIGNED_OUT,
                        subscription_id=revoked_row.id,
                        body=SIGNED_OUT_MESSAGE.format(
                            title=service.title, login=f" {login}" if login else ""
                        ),
                        path=f"/settings/connections?service={service.slug}",
                    )
                await own.commit()
            raise SignedOutError(
                self.provider,
                "the provider revoked the grant; sign in again to restore the connection",
            )
        if not response.is_success:
            raise OauthRefreshError(
                self.provider, f"HTTP {response.status_code} from the token endpoint"
            )
        if not tokens.get("access_token"):
            raise OauthRefreshError(self.provider, "the token endpoint returned no access token")
        if tokens.get("refresh_token"):
            await connection.update_refresh_token(tokens["refresh_token"])
        if (
            requested_scopes
            and tokens.get("scope")
            and set(tokens["scope"].split()) != set(requested_scopes)
        ):
            # The provider ignored the narrowing. The sandbox must never hold this token.
            raise OauthRefreshError(
                self.provider,
                f"asked for scope(s) {' '.join(requested_scopes)}; "
                f"the token came back with {tokens['scope']!r}",
            )
        try:
            lifetime = int(tokens.get("expires_in", 3600))
        except (TypeError, ValueError) as error:
            raise OauthRefreshError(
                self.provider, "the token endpoint returned a malformed expires_in"
            ) from error
        return tokens["access_token"], datetime.now(UTC) + timedelta(seconds=lifetime)

    async def evict_access_token(self, session: AsyncSession, connection_id: str) -> None:
        """Revoke the access tokens kept for a connection, its scope variants included."""
        await VaultSecret.revoke_tokens(session, Audience.oauth(connection_id))

    async def revoke_grant(self, refresh_token: str) -> None:
        """Ask the provider to revoke the grant of ``refresh_token`` (RFC 7009). The
        client authenticates as it does on the token endpoint. Raises
        ``OauthRevokeError`` when the provider does not confirm."""
        data = {"token": refresh_token, "token_type_hint": "refresh_token"}
        async with _http() as http:
            try:
                response = await post_token(
                    http,
                    self.revocation_endpoint,
                    data,
                    client_id=self.client_id,
                    client_secret=self.client_secret,
                    basic_auth=self.basic_auth,
                    headers=self.token_headers,
                )
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                raise OauthRevokeError(self.provider, str(error)) from error
        if not response.is_success:
            raise OauthRevokeError(
                self.provider, f"HTTP {response.status_code} from the revocation endpoint"
            )


async def consume_connect(state: str) -> dict:
    """The context of the connect that ``state`` began. A state works once."""
    raw = await get_client().getdel(f"oauth:connect:{state}")
    if not raw:
        raise OauthExchangeError(
            "oauth",
            "unknown or expired state; start the connect flow again",
            context={},
        )
    return json.loads(raw)


async def complete_connect(
    *, state: str, code: str, installation_id: str = ""
) -> tuple[dict, dict]:
    """Consume the single-use state and exchange the code. Returns ``(tokens,
    pending)``; the caller stores the grant, because only it knows the account. The
    exchange forwards the callback's ``installation_id``."""
    pending = await consume_connect(state)
    provider = pending["provider"]
    # A manager answers as RFC 6749 says, for each provider that it manages. So does the
    # authorization server of an MCP server, which is no service.
    service = None
    if not provider.startswith("mcp:"):
        service = service_registry.get(provider)
    if service and not service.is_managed():
        post = service.Authentication.post_token
    else:
        post = post_token
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": pending["redirect_uri"],
        "code_verifier": pending["code_verifier"],
        **pending["extra_token_params"],
    }
    if installation_id:
        data["installation_id"] = installation_id
    async with _http() as http:
        try:
            response = await post(
                http,
                pending["token_endpoint"],
                data,
                client_id=pending["client_id"],
                client_secret=pending["client_secret"],
                basic_auth=pending["basic_auth"],
                headers=pending["token_headers"],
            )
        except httpx.HTTPError as error:
            raise OauthExchangeError(
                provider, f"code exchange failed: {error}", context=pending
            ) from error
    if not response.is_success:
        raise OauthExchangeError(
            provider,
            f"code exchange failed: HTTP {response.status_code}",
            context=pending,
        )
    try:
        tokens = response.json()
    except ValueError as error:
        raise OauthExchangeError(
            provider, "the token endpoint returned malformed JSON", context=pending
        ) from error
    if not isinstance(tokens, dict):
        raise OauthExchangeError(
            provider, "the token endpoint returned malformed JSON", context=pending
        )
    return tokens, pending


async def fetch_identity(endpoint: str, access_token: str) -> dict:
    """The provider's facts for a fresh token, or {} on any failure, so a missing
    label never fails the consent."""
    async with _http() as http:
        try:
            response = await http.get(endpoint, headers={"Authorization": f"Bearer {access_token}"})
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return {}
    return payload if isinstance(payload, dict) else {}


# Eight attempts, 2 seconds apart at first and then twice as long each time. The waits
# add up to about four minutes, which outlasts a short outage of the provider.
_REVOKE_RETRIES: StepOptions = {
    "retries_allowed": True,
    "max_attempts": 8,
    "interval_seconds": 2.0,
}


@engine.workflow(name=REVOKE_GRANT_WORKFLOW)
async def revoke_grant_at_provider(grant_id: str) -> None:
    """End a revoked grant at its provider, after the revoke commits. The call runs
    again while the provider does not confirm, and the workflow fails when its attempts
    run out. In both cases the row then loses what it kept for the call."""
    try:
        await engine.run_step(_REVOKE_RETRIES, post_revocation, grant_id)
    finally:
        await engine.run_step(StepOptions(name="forget_revocation"), forget_revocation, grant_id)


async def post_revocation(grant_id: str) -> None:
    """Post what the row ``grant_id`` kept at its revoke to the provider. A row that
    kept nothing is done: a new consent made it live again, or the call already ended.
    No session is open while the provider answers."""
    async with step_session() as session:
        grant = await session.get(VaultSecret, grant_id)
        provider = grant.audience
        revocation = grant.secrets.get("revocation")
    if revocation:
        client = OauthClient(provider=provider, **revocation["client"])
        await client.revoke_grant(revocation["refresh_token"])


async def forget_revocation(grant_id: str) -> None:
    """Clear what the revoked row ``grant_id`` kept for the provider's call. A row that
    a new consent made live again keeps its secrets."""
    async with step_session() as session:
        await session.execute(
            update(VaultSecret)
            .where(VaultSecret.id == grant_id, VaultSecret.revoked_at.is_not(None))
            .values(secrets={})
        )
