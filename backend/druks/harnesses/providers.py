import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import time
import urllib.parse
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import ClassVar
from urllib.parse import urlencode

import httpx
from drukbox_sdk import Secret
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from druks.core.utils.time import ensure_utc
from druks.exceptions import LockHeldError
from druks.locks import lock
from druks.notifications.datastructures import LoginNoticeReason
from druks.notifications.models import Notification
from druks.notifications.outbox import notify_account
from druks.redis import get_client
from druks.sandbox import gate
from druks.sandbox.client import sandbox_client
from druks.sandbox.constants import MAX_AGENT_TIMEOUT_SECONDS
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.exceptions import MissingSecretError
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.usage.models import UsageScrape

from . import exceptions
from .constants import (
    API_KEY,
    CONNECT_PENDING_PREFIX,
    LOGIN,
    MODELS_DEV_URL,
    REFRESH_LOCK_PREFIX,
    SETUP_TOKEN,
    SIGN_IN_PREFIX,
    SIGN_IN_TTL,
    SUBSCRIPTION_DISCONNECTED_MESSAGE,
)
from .datastructures import (
    CodexToken,
    CompletedConnect,
    OAuthToken,
    ParsedMetric,
    ParsedUsage,
    ProviderRequest,
    RotationResult,
)
from .models import ProviderCatalog

logger = logging.getLogger(__name__)

_TOKEN_REQUEST_TIMEOUT_SECONDS = 30.0
# A refresh answer with one of these codes means the refresh token is dead.
# Anthropic sends invalid_grant. OpenAI sends refresh_token_expired,
# refresh_token_reused, or refresh_token_invalidated.
_DEAD_REFRESH_TOKEN_CODES = (
    "invalid_grant",
    "refresh_token_expired",
    "refresh_token_reused",
    "refresh_token_invalidated",
)
_USAGE_TIMEOUT_SECONDS = 20.0
_CATALOG_TIMEOUT_SECONDS = 20.0
# Why a fetch of the model list fails when its login is at fault, not the provider.
_REFUSED_LOGIN_TAGS = {"no_token", "token_expired", "unauthorized", "forbidden_scope"}
_OPENAI_MODELS_URL = "https://api.openai.com/v1/models"
# The platform lists every model on the account; only these run a coding agent.
_OPENAI_CHAT_MODEL = re.compile(r"^(gpt-|o\d)")
_OPENAI_NON_CHAT_MARKERS = (
    "-realtime",
    "-audio",
    "-tts",
    "-transcribe",
    "-image",
    "-search",
    "-instruct",
    "-embedding",
)
# How often a fetch asks again while another refresher holds the row lock.
_LOCK_POLL_SECONDS = 0.5

Token = OAuthToken | CodexToken

_WEEKLY_WINDOWS = TypeAdapter(tuple[ParsedMetric, ...])


class Provider:
    """Who answers and bills a model request. A provider owns how its subscription
    is granted, refreshed, and metered; every harness that drives it runs on that row."""

    id: ClassVar[str]
    label: ClassVar[str]
    # What this provider bills: "subscription", "api_key", or both.
    billing_options: ClassVar[frozenset[str]]
    # The connect-flow pending state (PKCE verifier + state) lives in Redis this
    # long — enough to authorize and paste, short enough that an abandoned attempt
    # clears.
    connect_ttl: ClassVar[timedelta] = timedelta(minutes=10)
    # OAuth refresh config (set by providers that offer a subscription).
    REFRESH_MARGIN: ClassVar[timedelta]
    _TOKEN_URL: ClassVar[str]
    _CLIENT_ID: ClassVar[str]

    @classmethod
    def get_secret(cls, key: str) -> Secret:
        """The Drukbox entry that puts ``key`` in a box as a placeholder: the
        host, variable, header, and prefix this provider's API takes."""
        raise NotImplementedError

    @property
    def sign_in(self) -> str:
        """How a person signs in with a subscription: ``login`` runs this provider's own
        flow, ``token`` takes a pasted token."""
        return "login"

    @classmethod
    def parse_token(cls, token: str) -> tuple[dict, datetime]:
        """The credentials a pasted subscription token grants, and their expiry. Raises
        :class:`ConnectError` for a token of another shape, or for a provider that signs
        in through its flow only."""
        raise exceptions.ConnectError(f"{cls.label} does not sign in with a pasted token.")

    @classmethod
    async def start_connection(cls, *, account_id: str) -> dict:
        """Mint PKCE state under a single-use flow id; return the challenge the
        operator answers. The flow binds ``account_id``, the operator who starts it."""
        verifier = _b64url(secrets.token_bytes(64))
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        url, state = cls.authorize_url(verifier=verifier, challenge=challenge)
        flow_id = secrets.token_urlsafe(24)
        pending = json.dumps(
            {
                "verifier": verifier,
                "state": state,
                "account_id": account_id,
            }
        )
        await get_client().set(f"{CONNECT_PENDING_PREFIX}{flow_id}", pending, ex=cls.connect_ttl)
        return {"method": "code", "connection_id": flow_id, "authorize_url": url}

    @classmethod
    async def complete_connection(
        cls, *, flow_id: str, pasted: str, is_single_use: bool = True
    ) -> CompletedConnect:
        """Exchange the pasted code with the flow's state, or raise :class:`ConnectError`.
        A failure also ends a single-use flow. Another flow stays for a new paste."""
        key = f"{CONNECT_PENDING_PREFIX}{flow_id}"
        if is_single_use:
            pending = await get_client().getdel(key)
        else:
            pending = await get_client().get(key)
        if not pending:
            raise exceptions.ConnectError("This connect attempt expired — start it again.")
        expected = json.loads(pending)

        code, pasted_state = _parse_pasted(pasted)
        if not code:
            raise exceptions.ConnectError("Couldn't find an authorization code in what you pasted.")
        if pasted_state and pasted_state != expected["state"]:
            raise exceptions.ConnectError(
                "That code is from a different connect attempt — start it again."
            )

        completed = await cls._complete(
            code=code, verifier=expected["verifier"], account_id=expected["account_id"]
        )
        await get_client().delete(key)
        return completed

    @classmethod
    async def start_sign_in(cls, account_id: str) -> dict:
        """Start a connect flow as the person's sign-in at the provider. It takes the place
        of their sign-in before it. Returns the flow's challenge."""
        challenge = await cls.start_connection(account_id=account_id)
        sign_in = {
            "flow_id": challenge["connection_id"],
            # The provider's page where the person approves Druks.
            "page": challenge["authorize_url"],
            # The code that the person enters on that page, for a device flow.
            "code": challenge.get("user_code", ""),
            "deadline": (_utc_now() + cls.connect_ttl).isoformat(),
            "failure": "",
        }
        await get_client().set(
            cls._get_sign_in_key(account_id), json.dumps(sign_in), ex=SIGN_IN_TTL
        )
        return challenge

    @classmethod
    async def get_sign_in(cls, account_id: str) -> dict | None:
        """The person's sign-in at the provider: its flow, the provider's page, the code to
        enter there, the flow's deadline, and why it failed. None once it ends."""
        if sign_in := await get_client().get(cls._get_sign_in_key(account_id)):
            return json.loads(sign_in)

    @classmethod
    async def fail_sign_in(cls, account_id: str, flow_id: str, failure: str) -> None:
        """Keep why the flow ``flow_id`` ended, while it is still the person's sign-in."""
        sign_in = await cls.get_sign_in(account_id)
        if sign_in and sign_in["flow_id"] == flow_id:
            await get_client().set(
                cls._get_sign_in_key(account_id),
                json.dumps({**sign_in, "failure": failure}),
                keepttl=True,
            )

    @classmethod
    async def end_sign_in(cls, account_id: str) -> None:
        """Forget the person's sign-in and the flow that it waits on."""
        if sign_in := await cls.get_sign_in(account_id):
            await get_client().delete(
                cls._get_sign_in_key(account_id), f"{CONNECT_PENDING_PREFIX}{sign_in['flow_id']}"
            )

    @classmethod
    def _get_sign_in_key(cls, account_id: str) -> str:
        return f"{SIGN_IN_PREFIX}{cls.id}:{account_id}"

    @classmethod
    async def check_connection(cls, *, flow_id: str) -> CompletedConnect | None:
        """The connect of a device flow after the operator approves it. None until then."""
        raise exceptions.ConnectError(f"{cls.label} does not connect with a device code.")

    @classmethod
    async def _complete(cls, *, code: str, verifier: str, account_id: str) -> CompletedConnect:
        payload, provider_email, refresh_token_expires_at = await cls.exchange(
            code=code, verifier=verifier
        )
        if not provider_email:
            raise exceptions.ConnectError(
                "The provider returned no account email — authorize with an account "
                "that has one and try again."
            )
        _, expires_at = cls._refresh_state(payload)
        return CompletedConnect(
            payload=payload,
            provider_email=provider_email,
            expires_at=expires_at,
            refresh_token_expires_at=refresh_token_expires_at,
            account_id=account_id,
        )

    @classmethod
    def authorize_url(cls, *, verifier: str, challenge: str) -> tuple[str, str]:
        """Build this provider's PKCE authorize URL; return (url, state), where
        ``state`` is what the provider echoes back so complete_connection can
        verify the round-trip."""
        raise NotImplementedError

    @classmethod
    async def exchange(
        cls, *, code: str, verifier: str
    ) -> tuple[dict, str | None, datetime | None]:
        """Exchange the authorization code for tokens; return (subscription
        payload, provider-reported account email, when the refresh token ends)."""
        raise NotImplementedError

    @classmethod
    async def get_subscription(
        cls, session: AsyncSession, account_id: str | None, *, subscription_id: str | None = None
    ) -> VaultSecret:
        """The subscription a call runs with: the selected row, read fresh so a
        vanished one fails the call; else ``account_id``'s own. A miss raises."""
        if subscription_id:
            if row := await VaultSecret.reload(session, subscription_id):
                return row
            raise exceptions.HarnessNotConnectedError(
                "the selected subscription was removed — reconnect it in Settings → Providers."
            )
        if row := await VaultSecret.lookup(
            session, SecretKind.SUBSCRIPTION, Audience.provider(cls.id), account_id
        ):
            return row
        raise exceptions.HarnessNotConnectedError(
            f"connect your {cls.label} subscription in Settings → Providers."
        )

    @classmethod
    def get_identity(cls, subscription: VaultSecret) -> dict:
        """The subscription's non-secret facts, for the login a box sees."""
        return dict(subscription.identity)

    @classmethod
    def get_credential_type(cls, credential: VaultSecret) -> str:
        """The type of ``credential``. Credentials of one type get the same models, so they
        share one model list."""
        return LOGIN if credential.kind == SecretKind.SUBSCRIPTION else API_KEY

    @classmethod
    def load_token(cls, subscription: VaultSecret, *, now: datetime | None = None) -> Token:
        """Read + validate ``subscription``'s access token, or raise
        :class:`OAuthTokenError`. Read-only; never refreshes."""
        token = cls._token_from_credentials(dict(subscription.secrets))
        moment = now or _utc_now()
        if token.expires_at and token.expires_at <= moment:
            raise exceptions.OAuthTokenError(
                "token_expired", f"access token expired at {token.expires_at.isoformat()}"
            )
        return token

    @classmethod
    def _token_from_credentials(cls, data: dict) -> Token:
        """Extract the token object from the stored payload; raise
        ``OAuthTokenError('no_token')`` if absent."""
        raise NotImplementedError

    @classmethod
    async def issue_token(
        cls, session: AsyncSession, subscription_id: str, *, except_host_id: str = ""
    ) -> Token:
        """The token a box can use now. A due token rotates first, while the
        subscription is idle or the token is urgent. The gate holds every other
        fetch and every new call until the rotation and its refresh requests end.
        Raises :class:`MissingSecretError` when a person must reconnect, or
        :class:`OAuthTokenError` when a later fetch can recover."""
        row = await VaultSecret.reload(session, subscription_id)
        rotation = None
        if row and cls.refresh_is_due(row):
            async with gate.shut(subscription_id) as is_idle:
                if is_idle or cls.refresh_is_urgent(row):
                    # A refresher that holds the row lock keeps it for its token
                    # request. Wait for it, then read the row it advanced.
                    deadline = time.monotonic() + _TOKEN_REQUEST_TIMEOUT_SECONDS
                    rotation = await cls.rotate_token(
                        session, subscription_id, except_host_id=except_host_id
                    )
                    while rotation.action == "locked" and time.monotonic() < deadline:
                        await asyncio.sleep(_LOCK_POLL_SECONDS)
                        rotation = await cls.rotate_token(
                            session, subscription_id, except_host_id=except_host_id
                        )
            row = await VaultSecret.reload(session, subscription_id)
        if not row:
            raise MissingSecretError(
                f"the {cls.label} subscription is disconnected — "
                "reconnect it in Settings → Providers."
            )
        try:
            return cls.load_token(row)
        except exceptions.OAuthTokenError as error:
            if rotation and rotation.action != "no_refresh_token":
                raise
            raise MissingSecretError(
                f"{error} — reconnect the {cls.label} subscription in Settings → Providers."
            ) from error

    @classmethod
    async def rotate_token(
        cls,
        session: AsyncSession,
        subscription_id: str,
        *,
        now: datetime | None = None,
        margin: timedelta | None = None,
        except_host_id: str = "",
    ) -> RotationResult:
        """Refresh one subscription's token when it is inside the expiry margin.
        A Redis lock elects one refresher per row; the loser reports ``locked``
        and never presents the refresh token a concurrent token request may have burned.
        A refresh that succeeds requests a refresh for every live box on the
        subscription, except ``except_host_id``, whose answer carries it."""
        moment = now or _utc_now()
        row = await VaultSecret.reload(session, subscription_id)
        if not row:
            return RotationResult(
                cls.id, "failed", error="no_credentials", subscription_id=subscription_id
            )
        data = dict(row.secrets)
        refresh_token, expires_at = cls._refresh_state(data)
        if not refresh_token:
            return RotationResult(cls.id, "no_refresh_token", subscription_id=subscription_id)

        limit = margin if margin is not None else cls.REFRESH_MARGIN
        if expires_at and expires_at - moment > limit:
            return RotationResult(
                cls.id, "fresh", expires_at=expires_at, subscription_id=subscription_id
            )

        refresh_lock = AsyncExitStack()
        try:
            await refresh_lock.enter_async_context(
                lock(f"{REFRESH_LOCK_PREFIX}{subscription_id}", blocking=False)
            )
        except LockHeldError:
            return RotationResult(cls.id, "locked", subscription_id=subscription_id)
        async with refresh_lock:
            # Re-read after winning the lock: the previous holder may have
            # advanced this lineage (or deleted the row) after our first read.
            row = await VaultSecret.reload(session, subscription_id)
            if not row:
                return RotationResult(
                    cls.id, "failed", error="no_credentials", subscription_id=subscription_id
                )
            data = dict(row.secrets)
            refresh_token, expires_at = cls._refresh_state(data)
            if not refresh_token:
                return RotationResult(cls.id, "no_refresh_token", subscription_id=row.id)
            if expires_at and expires_at - moment > limit:
                return RotationResult(
                    cls.id, "fresh", expires_at=expires_at, subscription_id=row.id
                )

            credential_type = cls.get_credential_type(row)
            try:
                grant = await _post_grant(cls._TOKEN_URL, cls._grant_body(refresh_token))
                new_expiry = cls._apply_refresh(data, grant, moment)
            except exceptions.GrantError as exc:
                if exc.tag == "invalid_grant":
                    # The provider revoked this row's refresh lineage;
                    # presenting it again can never succeed. Drop only this
                    # subscription so the provider reads as disconnected — the
                    # UI shows Reconnect and the next tick has no row to hammer.
                    await row.revoke("invalid_grant")
                    # A warning that this login expires asks for the same sign-in.
                    await Notification.resolve_notices(
                        session, account=None, subscription_id=row.id
                    )
                    # The notification commits with the revoke, so neither goes alone.
                    await notify_account(
                        session,
                        row.account_id,
                        reason=LoginNoticeReason.SUBSCRIPTION_DISCONNECTED,
                        subscription_id=row.id,
                        body=SUBSCRIPTION_DISCONNECTED_MESSAGE.format(provider=cls.label),
                        path="/settings/providers",
                    )
                    await session.commit()
                    logger.warning(
                        "%s subscription %s auto-disconnected after invalid_grant; "
                        "reconnect to restore",
                        cls.id,
                        row.id,
                    )
                return RotationResult(cls.id, "failed", error=exc.tag, subscription_id=row.id)
            except ValueError:
                return RotationResult(
                    cls.id, "failed", error="bad_response", subscription_id=row.id
                )

            await row.update_secrets(data, expires_at=new_expiry)
            # The grant is externally anchored — the provider may have killed
            # the old refresh token the moment it issued this one — so the new
            # lineage must be committed before the lock releases; deferring to
            # the step's own commit would let a concurrent refresher take the
            # freed lock and re-present the superseded token.
            await session.commit()
            # The refresh requests go out before the lock releases: a rotation
            # ends the value every box on this subscription holds.
            await sandbox_client.request_refreshes(session, row.id, except_host_id=except_host_id)
        if row.is_live and cls.get_credential_type(row) != credential_type:
            # The person changed plan, and Druks can have no list for a login of the new type.
            await cls.refresh_catalog(session, row)
            await session.commit()
        return RotationResult(cls.id, "refreshed", expires_at=new_expiry, subscription_id=row.id)

    @classmethod
    def refresh_is_due(cls, subscription: VaultSecret) -> bool:
        """Expiry inside the refresh margin, or past."""
        _, expires_at = cls._refresh_state(dict(subscription.secrets))
        return bool(expires_at) and expires_at - _utc_now() <= cls.REFRESH_MARGIN

    @classmethod
    def refresh_is_urgent(cls, subscription: VaultSecret) -> bool:
        """Expiry inside the call horizon: a mid-run 401 is unavoidable."""
        _, expires_at = cls._refresh_state(dict(subscription.secrets))
        horizon = timedelta(seconds=MAX_AGENT_TIMEOUT_SECONDS)
        return bool(expires_at) and expires_at - _utc_now() < horizon

    @classmethod
    def needs_refresh(cls, subscription: VaultSecret) -> bool:
        """Whether the access token is inside its refresh margin. Unreadable
        or expired reads False: nothing live to protect, rotate ungated."""
        try:
            token = cls._token_from_credentials(dict(subscription.secrets))
        except exceptions.OAuthTokenError:
            return False
        now = _utc_now()
        return bool(token.expires_at) and now < token.expires_at <= now + cls.REFRESH_MARGIN

    @classmethod
    def _refresh_state(cls, data: dict) -> tuple[str | None, datetime | None]:
        """Return (refresh_token, current_expiry) from the stored payload."""
        raise NotImplementedError

    @classmethod
    def _grant_body(cls, refresh_token: str) -> dict:
        """The JSON body for this provider's refresh grant."""
        raise NotImplementedError

    @classmethod
    def _apply_refresh(cls, data: dict, grant: dict, now: datetime) -> datetime | None:
        """Merge the grant response into ``data`` in place; return the new
        expiry. Raise ``ValueError`` if the response is unusable."""
        raise NotImplementedError

    @classmethod
    def has_usage(cls, subscription: VaultSecret) -> bool:
        """Whether the provider answers the usage endpoint for this subscription's token."""
        return True

    @classmethod
    async def fetch_usage(
        cls, session: AsyncSession, subscription: VaultSecret, *, now: datetime | None = None
    ) -> ParsedUsage:
        """Fetch + parse the subscription's remaining-quota snapshot, refreshing
        the token once on a 401. A provider can revoke an access token
        server-side while its JWT ``exp`` is still days out (a subscription
        change does exactly this), so the 401 — not the stored expiry — is what
        says the token is dead."""
        parsed = await cls._usage_snapshot(subscription, now=now)
        if parsed.error != "unauthorized":
            return parsed
        # rotate_token drops the row when the refresh lineage is also revoked,
        # so the account then reads disconnected and the card asks for a Reconnect.
        result = await cls.rotate_token(session, subscription.id, margin=timedelta.max)
        refreshed = await VaultSecret.reload(session, subscription.id)
        if result.action != "refreshed" or not refreshed:
            return ParsedUsage(ok=False, error="auth_required")
        return await cls._usage_snapshot(refreshed, now=now)

    @classmethod
    async def _usage_snapshot(
        cls, subscription: VaultSecret, *, now: datetime | None = None
    ) -> ParsedUsage:
        """One fetch of the usage endpoint. Auth/HTTP failures collapse to a
        ``ParsedUsage(ok=False, error=<tag>)`` so they never look like
        '0 metrics'."""
        try:
            token = cls.load_token(subscription, now=now)
            request = cls._usage_request(token)
        except exceptions.OAuthTokenError as exc:
            return ParsedUsage(ok=False, error=exc.tag)
        except NotImplementedError:
            return ParsedUsage(ok=False, error="unsupported")
        try:
            async with httpx.AsyncClient(timeout=_USAGE_TIMEOUT_SECONDS) as client:
                response = await client.get(request.url, headers=request.headers)
        except httpx.TimeoutException:
            return ParsedUsage(ok=False, error="timeout")
        except httpx.HTTPError as exc:
            logger.warning("usage request failed for %s: %s", cls.id, exc, exc_info=True)
            return ParsedUsage(ok=False, error="network")

        if response.status_code == 200:
            return cls._parse_usage(response.text)
        tag = error_tag(response.status_code)
        logger.warning(
            "usage endpoint %s for %s: %s",
            response.status_code,
            cls.id,
            response.text[:300],
        )
        return ParsedUsage(ok=False, error=tag)

    @classmethod
    async def poll_usage(
        cls, session: AsyncSession, subscription: VaultSecret
    ) -> dict[str, object]:
        """Fetch the subscription's quota snapshot and persist it as that
        account's UsageScrape row."""
        account_id = subscription.account_id
        try:
            parsed = await cls.fetch_usage(session, subscription)
        except Exception:  # noqa: BLE001 — a crashed scrape records an error row, not a failed refresh
            logger.warning("usage fetch crashed for %s", cls.id, exc_info=True)
            await UsageScrape(
                provider=cls.id,
                account_id=account_id,
                parse_ok=False,
                raw_output=None,
                error="crashed",
            ).save(session)
            return {
                "provider": cls.id,
                "account_id": account_id,
                "status": "errored",
                "parse_ok": False,
                "error": "crashed",
            }

        snapshot = UsageScrape(
            provider=cls.id,
            account_id=account_id,
            parse_ok=parsed.ok,
            raw_output=parsed.raw[-8000:] if parsed.raw else None,  # cap to avoid bloat
            error=parsed.error if not parsed.ok else None,
            plan_tier=parsed.plan_tier,
            unlimited=parsed.unlimited,
            main_limit_reached=parsed.main_limit_reached,
        )
        if parsed.five_hour:
            snapshot.five_hour_percent_left = parsed.five_hour.percent_left
            snapshot.five_hour_resets_at = parsed.five_hour.resets_at
        snapshot.weeks = _WEEKLY_WINDOWS.dump_python(parsed.weeks, mode="json")
        snapshot.unavailable_models = {
            model: available_at.isoformat()
            for model, available_at in parsed.unavailable_models.items()
        }
        await snapshot.save(session)
        return {
            "provider": cls.id,
            "account_id": account_id,
            "status": "recorded",
            "parse_ok": parsed.ok,
            "error": parsed.error if not parsed.ok else None,
        }

    @classmethod
    def _usage_request(cls, token: Token) -> ProviderRequest:
        """The authenticated request for the usage endpoint."""
        raise NotImplementedError

    @classmethod
    def _parse_usage(cls, raw: str) -> ParsedUsage:
        """Map the usage endpoint's JSON body into :class:`ParsedUsage`."""
        return ParsedUsage(ok=False, error="unsupported")

    @classmethod
    async def fetch_catalog(
        cls, subscription: VaultSecret | None = None, *, key: str | None = None
    ) -> tuple[dict, ...]:
        """The models this provider offers, ``{"id", "label"}`` each with ids
        namespaced ``provider/model``. Raises :class:`CatalogError`."""
        request = cls._catalog_request(subscription, key)
        return cls._parse_catalog(
            await read_catalog(request.url, request.headers),
            billing="subscription" if subscription else "api_key",
        )

    @classmethod
    async def refresh_catalog(
        cls, session: AsyncSession, credential: VaultSecret | None = None
    ) -> list[ProviderCatalog]:
        """Store fresh model lists, and return them: the shared list, read over the key, and
        the list of each type of login, read over one login of that type. ``credential``
        refreshes only the list read over it. A failed fetch logs and keeps the stored
        list."""
        audience = Audience.provider(cls.id)
        if credential:
            credentials = [credential]
        else:
            key = await VaultSecret.lookup(session, SecretKind.STATIC, audience)
            subscriptions = await VaultSecret.list_subscriptions(session, audience)
            credentials = [key, *subscriptions] if key else subscriptions
        # The writes wait for every fetch, because a written row keeps its lock.
        fetched = {}
        for source in credentials:
            credential_type = cls.get_credential_type(source)
            if credential_type in fetched:
                continue
            try:
                if source.kind == SecretKind.SUBSCRIPTION:
                    fetched[credential_type] = await cls.fetch_catalog(source)
                else:
                    fetched[credential_type] = await cls.fetch_catalog(key=source.secrets["value"])
            except (exceptions.CatalogError, exceptions.OAuthTokenError) as exc:
                logger.warning("catalog refresh for %s failed: %s", cls.id, exc.tag)
                # Another login of the type helps only when this one is at fault.
                if exc.tag not in _REFUSED_LOGIN_TAGS:
                    fetched[credential_type] = ()
        if not credential and not await VaultSecret.lookup(session, SecretKind.STATIC, audience):
            # An admin can remove the key during the fetch.
            fetched.pop(API_KEY, None)
            if shared := await ProviderCatalog.lookup(session, cls.id):
                await shared.delete()
        return [
            await ProviderCatalog.create(
                session, cls.id, list(models), label=cls.label, credential_type=credential_type
            )
            for credential_type, models in fetched.items()
            if models
        ]

    @classmethod
    async def check_key(cls, key: str) -> None:
        """Make one call that ``key`` authenticates: the provider's model list. Raises
        :class:`KeyCheckError` with the reason."""
        try:
            await cls.fetch_catalog(key=key)
        except exceptions.CatalogError as error:
            if error.tag in ("unauthorized", "forbidden_scope"):
                raise exceptions.KeyCheckError(
                    f"{cls.label} refused the key ({error.tag}). Check the key, and paste it again."
                ) from error
            raise exceptions.KeyCheckError(
                f"Druks could not check the key at {cls.label} ({error.tag}). Try again."
            ) from error

    @classmethod
    def _catalog_request(cls, subscription: VaultSecret | None, key: str | None) -> ProviderRequest:
        """The request for this provider's model list, authenticated by ``subscription``
        or ``key``."""
        raise NotImplementedError

    @classmethod
    def _parse_catalog(cls, raw: str, *, billing: str) -> tuple[dict, ...]:
        """Namespaced ``{"id", "label"}`` entries from the model-list body
        fetched on ``billing``; raises :class:`CatalogError` on a body offering
        nothing."""
        raise NotImplementedError


def get_providers() -> tuple[Provider, ...]:
    """The registry: one of every ``Provider`` subclass, sorted by id for a
    stable order."""
    return tuple(sorted((provider() for provider in Provider.__subclasses__()), key=lambda p: p.id))


def get_provider(provider_id: str) -> Provider:
    """The provider registered under ``provider_id``; a miss raises ``KeyError``."""
    for provider in get_providers():
        if provider.id == provider_id:
            return provider
    raise KeyError(provider_id)


def is_registered(provider_id: str) -> bool:
    return any(provider.id == provider_id for provider in get_providers())


async def provider_label(session: AsyncSession, provider_id: str) -> str:
    """What to call a provider: the registry's name, or the one its catalog
    carries for a provider the operator added by key. A model can name a removed
    provider, which has only its ID."""
    if is_registered(provider_id):
        return get_provider(provider_id).label
    catalog = await ProviderCatalog.lookup(session, provider_id)
    return catalog.label if catalog else provider_id


def _utc_now() -> datetime:
    return datetime.now(UTC)


def jwt_claims(token: str) -> dict | None:
    """Best-effort read of a JWT's claims (no signature check)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError, json.JSONDecodeError):
        return
    return claims if isinstance(claims, dict) else None


def jwt_expiry(token: str) -> datetime | None:
    """Best-effort read of a JWT's ``exp`` claim (no signature check)."""
    claims = jwt_claims(token) or {}
    try:
        return datetime.fromtimestamp(claims["exp"], tz=UTC)
    except (KeyError, TypeError, OverflowError, OSError, ValueError):
        return


def parse_epoch_expiry(value: object) -> datetime | None:
    """Claude stores ``expiresAt`` as epoch millis; tolerate seconds."""
    if not isinstance(value, (int, float)):
        return
    seconds = value / 1000 if value > 1e12 else value
    try:
        return datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return


def error_tag(status_code: int) -> str:
    return {
        401: "unauthorized",
        403: "forbidden_scope",
        429: "rate_limited",
    }.get(status_code, f"http_{status_code}")


async def read_catalog(url: str, headers: dict) -> str:
    """The body of a model catalog. Raises :class:`CatalogError` tagged with why none came
    back."""
    try:
        async with httpx.AsyncClient(timeout=_CATALOG_TIMEOUT_SECONDS) as client:
            response = await client.get(url, headers=headers)
    except httpx.TimeoutException as exc:
        raise exceptions.CatalogError("timeout") from exc
    except httpx.HTTPError as exc:
        raise exceptions.CatalogError("network") from exc
    if response.status_code != 200:
        raise exceptions.CatalogError(error_tag(response.status_code))
    return response.text


async def _post_grant(url: str, body: dict) -> dict:
    """POST a refresh grant and return the parsed grant dict. Raises
    :class:`GrantError` tagged with why no usable grant came back."""
    try:
        async with httpx.AsyncClient(timeout=_TOKEN_REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(url, json=body)
    except httpx.HTTPError as exc:
        logger.warning("token refresh request failed (%s): %s", url, exc, exc_info=True)
        raise exceptions.GrantError("network") from exc
    if response.status_code != 200:
        logger.warning(
            "token refresh returned %s (%s): %s",
            response.status_code,
            url,
            response.text[:300],
        )
        if any(code in response.text for code in _DEAD_REFRESH_TOKEN_CODES):
            tag = "invalid_grant"
        else:
            tag = f"http_{response.status_code}"
        raise exceptions.GrantError(tag)
    try:
        return response.json()
    except ValueError as exc:
        raise exceptions.GrantError("bad_response") from exc


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _parse_pasted(raw: str) -> tuple[str | None, str | None]:
    """Pull (code, state) out of whatever the operator pasted — a bare code, a
    ``code#state`` pair, a raw query string, or a full redirect URL."""
    value = raw.strip().strip("'\"")
    if not value:
        return None, None
    if "://" in value:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(value).query))
        return query.get("code"), query.get("state")
    if "#" in value:
        code, _, state = value.partition("#")
        return code, state
    if "code=" in value:
        query = dict(urllib.parse.parse_qsl(value))
        return query.get("code"), query.get("state")
    return value, None


async def post_token(url: str, body: dict, *, form: bool) -> dict:
    """POST an authorization-code exchange (form- or JSON-encoded) and return the
    parsed grant. Raises :class:`ConnectError` with the provider's error text on
    any failure, so the operator sees why the connect didn't take."""
    try:
        async with httpx.AsyncClient(timeout=_TOKEN_REQUEST_TIMEOUT_SECONDS) as client:
            if form:
                response = await client.post(url, data=body)
            else:
                response = await client.post(url, json=body)
    except httpx.HTTPError as exc:
        logger.warning("token exchange request failed (%s): %s", url, exc, exc_info=True)
        raise exceptions.ConnectError("The request to the provider failed — try again.") from exc
    if response.status_code != 200:
        logger.warning(
            "token exchange returned %s (%s): %s",
            response.status_code,
            url,
            response.text[:300],
        )
        detail = response.text.strip()[:300] or f"HTTP {response.status_code}"
        raise exceptions.ConnectError(f"The provider rejected the connect: {detail}")
    try:
        return response.json()
    except ValueError as exc:
        raise exceptions.ConnectError("The provider returned an unreadable response.") from exc


_ANTHROPIC_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
# Beta flag the Claude CLI sends for OAuth-scoped endpoints.
_OAUTH_BETA = "oauth-2025-04-20"
_ANTHROPIC_VERSION = "2023-06-01"
_CLAUDE_CODE_USER_AGENT = "claude-code/2.1.0"
_SETUP_TOKEN_PREFIX = "sk-ant-oat01-"
# Anthropic documents one year for a ``claude setup-token``.
_SETUP_TOKEN_LIFETIME = timedelta(days=365)


class AnthropicProvider(Provider):
    id = "anthropic"
    label = "Anthropic"
    billing_options = frozenset({"subscription", "api_key"})

    # Longer than one call, so a busy subscription can wait for idle before its token is urgent.
    REFRESH_MARGIN = timedelta(seconds=MAX_AGENT_TIMEOUT_SECONDS, hours=1)
    _TOKEN_URL = "https://console.anthropic.com/v1/oauth/token"
    # Public Claude-Code OAuth client id.
    _CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
    # Connect-flow (PKCE code-paste): authorize on claude.ai, land on the
    # console.anthropic.com code page, exchange JSON with the state echoed in the
    # body.
    redirect_uri = "https://console.anthropic.com/oauth/code/callback"

    @classmethod
    def get_secret(cls, key: str) -> Secret:
        # The API takes a key in x-api-key. The catalog entry is a bearer for a
        # subscription token, so the key needs its own entry.
        return Secret(
            key,
            host="api.anthropic.com",
            auth_variable="ANTHROPIC_API_KEY",
            auth_header="x-api-key",
            auth_prefix="",
        )

    @property
    def sign_in(self) -> str:
        if get_settings().providers.anthropic.sign_in == "setup_token":
            return "token"
        return "login"

    @classmethod
    def check_sign_in(cls, method: str) -> None:
        """Refuse a sign-in method other than the one this installation offers."""
        offered = get_settings().providers.anthropic.sign_in
        if offered != method:
            raise exceptions.ConnectError(
                f"This installation signs in with {offered}, not {method}. "
                "See providers.anthropic.sign_in in druks.toml."
            )

    @classmethod
    async def start_connection(cls, *, account_id: str) -> dict:
        cls.check_sign_in("oauth")
        return await super().start_connection(account_id=account_id)

    @classmethod
    async def complete_connection(
        cls, *, flow_id: str, pasted: str, is_single_use: bool = True
    ) -> CompletedConnect:
        cls.check_sign_in("oauth")
        return await super().complete_connection(
            flow_id=flow_id, pasted=pasted, is_single_use=is_single_use
        )

    @classmethod
    def parse_token(cls, token: str) -> tuple[dict, datetime]:
        cls.check_sign_in("setup_token")
        token = token.strip()
        if not token.startswith(_SETUP_TOKEN_PREFIX):
            raise exceptions.ConnectError(
                "That is not a setup token. Run `claude setup-token` and paste the token it prints."
            )
        expires_at = datetime.now(UTC) + _SETUP_TOKEN_LIFETIME
        credentials = cls._credentials(
            access_token=token, scopes=["user:inference"], expires_at=expires_at
        )
        return credentials, expires_at

    @classmethod
    def _credentials(
        cls,
        *,
        access_token: str,
        scopes: list[str],
        expires_at: datetime | None,
        refresh_token: str = "",
    ) -> dict:
        """The payload a subscription row stores, in the shape of Claude Code's
        credentials file."""
        block: dict[str, object] = {"accessToken": access_token, "scopes": scopes}
        if refresh_token:
            block["refreshToken"] = refresh_token
        if expires_at:
            block["expiresAt"] = int(expires_at.timestamp() * 1000)
        return {"claudeAiOauth": block}

    @classmethod
    def get_identity(cls, subscription: VaultSecret) -> dict:
        token = cls._token_from_credentials(dict(subscription.secrets))
        return {**super().get_identity(subscription), "scopes": list(token.scopes)}

    @classmethod
    def has_usage(cls, subscription: VaultSecret) -> bool:
        # The usage endpoint reads the account. A setup token carries user:inference only.
        token = cls._token_from_credentials(dict(subscription.secrets))
        return token.scopes != ("user:inference",)

    @classmethod
    def get_credential_type(cls, credential: VaultSecret) -> str:
        credential_type = super().get_credential_type(credential)
        if credential_type == LOGIN and not cls.has_usage(credential):
            return SETUP_TOKEN
        return credential_type

    @classmethod
    def _token_from_credentials(cls, data: dict) -> OAuthToken:
        block = _oauth_block(data)
        if access := block.get("accessToken") or block.get("access_token"):
            return OAuthToken(
                access_token=access,
                expires_at=parse_epoch_expiry(block.get("expiresAt")),
                scopes=tuple(block.get("scopes") or ()),
                subscription_type=block.get("subscriptionType"),
            )
        raise exceptions.OAuthTokenError("no_token", "credentials file has no access token")

    @classmethod
    def _refresh_state(cls, data: dict) -> tuple[str | None, datetime | None]:
        block = _oauth_block(data)
        refresh = block.get("refreshToken") or block.get("refresh_token")
        return refresh, parse_epoch_expiry(block.get("expiresAt"))

    @classmethod
    def _grant_body(cls, refresh_token: str) -> dict:
        return {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": cls._CLIENT_ID,
        }

    @classmethod
    def authorize_url(cls, *, verifier: str, challenge: str) -> tuple[str, str]:
        # Anthropic's console flow echoes the PKCE verifier back as the OAuth
        # state, so that's what complete_connection checks.
        params = {
            "code": "true",
            "client_id": cls._CLIENT_ID,
            "response_type": "code",
            "redirect_uri": cls.redirect_uri,
            "scope": (
                "org:create_api_key user:profile user:inference "
                "user:sessions:claude_code user:mcp_servers user:file_upload"
            ),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": verifier,
        }
        return f"https://claude.ai/oauth/authorize?{urlencode(params)}", verifier

    @classmethod
    async def exchange(
        cls, *, code: str, verifier: str
    ) -> tuple[dict, str | None, datetime | None]:
        grant = await post_token(
            cls._TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "client_id": cls._CLIENT_ID,
                "code": code,
                "state": verifier,
                "redirect_uri": cls.redirect_uri,
                "code_verifier": verifier,
            },
            form=False,
        )
        expires_in = grant.get("expires_in")
        expires_at = datetime.now(UTC) + timedelta(seconds=expires_in) if expires_in else None
        credentials = cls._credentials(
            access_token=grant["access_token"],
            scopes=(grant.get("scope") or "").split(),
            expires_at=expires_at,
            refresh_token=grant["refresh_token"],
        )
        account = (grant.get("account") or {}).get("email_address")
        refresh_token_expires_in = grant.get("refresh_token_expires_in")
        refresh_token_expires_at = (
            datetime.now(UTC) + timedelta(seconds=refresh_token_expires_in)
            if refresh_token_expires_in
            else None
        )
        return credentials, account, refresh_token_expires_at

    @classmethod
    def _apply_refresh(cls, data: dict, grant: dict, now: datetime) -> datetime | None:
        block = _oauth_block(data)
        if access := grant.get("access_token"):
            block["accessToken"] = access
            if grant.get("refresh_token"):
                block["refreshToken"] = grant["refresh_token"]
            expires_in = grant.get("expires_in")
            if isinstance(expires_in, (int, float)):
                new_expiry = now + timedelta(seconds=expires_in)
                block["expiresAt"] = int(new_expiry.timestamp() * 1000)
                return new_expiry
            return parse_epoch_expiry(block.get("expiresAt"))
        raise ValueError("refresh response had no access_token")

    @classmethod
    def _usage_request(cls, token: OAuthToken) -> ProviderRequest:
        return ProviderRequest(_ANTHROPIC_USAGE_URL, cls.oauth_headers(token))

    @classmethod
    def oauth_headers(cls, token: OAuthToken) -> dict:
        return {
            "Authorization": f"Bearer {token.access_token}",
            "anthropic-beta": _OAUTH_BETA,
            "anthropic-version": _ANTHROPIC_VERSION,
            "User-Agent": _CLAUDE_CODE_USER_AGENT,
        }

    @classmethod
    def _parse_usage(cls, raw: str) -> ParsedUsage:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return ParsedUsage(ok=False, error="unparseable", raw=raw)
        if not isinstance(data, dict) or not any(k in data for k in ("five_hour", "seven_day")):
            return ParsedUsage(ok=False, error="unexpected_payload", raw=raw)
        try:
            five_hour, weeks = _claude_windows(data)
        except (KeyError, TypeError, ValueError):
            return ParsedUsage(ok=False, error="unexpected_payload", raw=raw)
        return ParsedUsage(ok=True, five_hour=five_hour, weeks=weeks, raw=raw)

    @classmethod
    def _catalog_request(cls, subscription: VaultSecret | None, key: str | None) -> ProviderRequest:
        if subscription:
            headers = cls.oauth_headers(cls.load_token(subscription))
        else:
            headers = {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
        return ProviderRequest("https://api.anthropic.com/v1/models?limit=100", headers)

    @classmethod
    def _parse_catalog(cls, raw: str, *, billing: str) -> tuple[dict, ...]:
        try:
            models = tuple(
                {"id": f"{cls.id}/{model['id']}", "label": model.get("display_name") or model["id"]}
                for model in json.loads(raw)["data"]
            )
        except json.JSONDecodeError as exc:
            raise exceptions.CatalogError("unparseable") from exc
        except (KeyError, TypeError, AttributeError) as exc:
            raise exceptions.CatalogError("unexpected_payload") from exc
        if models:
            return models
        raise exceptions.CatalogError("empty_list")


def _oauth_block(data: dict) -> dict:
    """Claude nests the OAuth fields under ``claudeAiOauth``; tolerate a
    flat shape too."""
    block = data.get("claudeAiOauth") if isinstance(data, dict) else None
    return block if isinstance(block, dict) else data


def _claude_windows(data: dict) -> tuple[ParsedMetric | None, tuple[ParsedMetric, ...]]:
    """The binding five-hour window and every weekly window in provider order."""
    five_hour, weekly = [], []
    for limit in data.get("limits") or []:
        # A limit can be scoped to something other than a model, which leaves
        # it counting toward the quota but with no model to name.
        scope = limit["scope"] or {}
        window = ParsedMetric(
            percent_left=max(0, min(100, round(100 - limit["percent"]))),
            resets_at=_parse_iso(limit.get("resets_at")),
            model=(scope.get("model") or {}).get("display_name"),
        )
        if limit["group"] == "weekly":
            weekly.append(window)
        elif limit["group"] == "session":
            five_hour.append(window)
    if not weekly and (fallback_week := _claude_metric(data.get("seven_day"))):
        weekly.append(fallback_week)
    binding_five_hour = ParsedMetric.binding(five_hour) or _claude_metric(data.get("five_hour"))
    weekly_windows = tuple(weekly)
    return binding_five_hour, weekly_windows


def _claude_metric(block: object) -> ParsedMetric | None:
    if not isinstance(block, dict):
        return
    utilization = block.get("utilization")
    percent_left = None
    if isinstance(utilization, (int, float)):
        percent_left = max(0, min(100, int(round(100 - utilization))))
    resets_at = _parse_iso(block.get("resets_at"))
    if percent_left is None and resets_at is None:
        return
    return ParsedMetric(percent_left=percent_left, resets_at=resets_at)


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return
    return ensure_utc(parsed)


# Namespaced claims OpenAI packs into the Codex access and id token JWTs.
OPENAI_AUTH_CLAIM = "https://api.openai.com/auth"
_OPENAI_PROFILE_CLAIM = "https://api.openai.com/profile"

# ChatGPT subscription usage endpoint — the standalone fetch the codex CLI's
# account/rateLimits/read RPC uses for the ``chatgpt`` auth app. Returns the
# same numbers /status shows without a completion.
_CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_CODEX_USER_AGENT = "codex-cli"

# A quota window is named by its declared length, not the slot it arrives in:
# a plan whose only quota is weekly reports it as the primary window.
_WEEKLY_WINDOW_MINIMUM_SECONDS = 24 * 3600


class OpenAiProvider(Provider):
    """The OpenAI vendor. An ``oauth`` subscription is a ChatGPT subscription
    (chatgpt.com/backend-api); an ``api_key`` subscription is the platform API
    (api.openai.com), paid per token."""

    id = "openai"
    label = "OpenAI"
    billing_options = frozenset({"subscription", "api_key"})

    REFRESH_MARGIN = timedelta(hours=24)
    _TOKEN_URL = "https://auth.openai.com/oauth/token"
    _CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
    # Connect-flow (device code): the operator enters a code at auth.openai.com,
    # and Druks polls for the grant.
    redirect_uri = "https://auth.openai.com/deviceauth/callback"
    # OpenAI expires a device code after 15 minutes.
    connect_ttl = timedelta(minutes=15)
    # This additional limit is a reserve quota, not a model's own quota.
    reserve_limit_name = "gpt-reserve"

    @classmethod
    def get_secret(cls, key: str) -> Secret:
        # The catalog entry: OPENAI_API_KEY as a bearer on api.openai.com.
        return Secret(key)

    @classmethod
    def get_identity(cls, subscription: VaultSecret) -> dict:
        tokens = subscription.secrets["tokens"]
        auth = (jwt_claims(tokens.get("id_token") or "") or {}).get(OPENAI_AUTH_CLAIM) or {}
        identity = {**super().get_identity(subscription), "account_id": tokens.get("account_id")}
        if plan := auth.get("chatgpt_plan_type"):
            identity["plan"] = plan
        return identity

    @classmethod
    def get_credential_type(cls, credential: VaultSecret) -> str:
        # ChatGPT offers some models only to some plan types.
        credential_type = super().get_credential_type(credential)
        if credential_type == LOGIN:
            return cls.get_identity(credential).get("plan", LOGIN)
        return credential_type

    @classmethod
    def _token_from_credentials(cls, data: dict) -> CodexToken:
        tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
        if access := tokens.get("access_token"):
            return CodexToken(
                access_token=access,
                expires_at=jwt_expiry(access),
                account_id=tokens.get("account_id"),
            )
        raise exceptions.OAuthTokenError("no_token", "codex auth file has no access token")

    @classmethod
    def _refresh_state(cls, data: dict) -> tuple[str | None, datetime | None]:
        tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
        return tokens.get("refresh_token"), jwt_expiry(tokens.get("access_token") or "")

    @classmethod
    def _grant_body(cls, refresh_token: str) -> dict:
        return {
            "client_id": cls._CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }

    @classmethod
    async def start_connection(cls, *, account_id: str) -> dict:
        device = await post_token(
            url="https://auth.openai.com/api/accounts/deviceauth/usercode",
            body={"client_id": cls._CLIENT_ID},
            form=False,
        )
        flow_id = secrets.token_urlsafe(24)
        pending = json.dumps(
            {
                "device_auth_id": device["device_auth_id"],
                "user_code": device["user_code"],
                "account_id": account_id,
            }
        )
        await get_client().set(
            name=f"{CONNECT_PENDING_PREFIX}{flow_id}", value=pending, ex=cls.connect_ttl
        )
        return {
            "method": "device",
            "connection_id": flow_id,
            "authorize_url": "https://auth.openai.com/codex/device",
            "user_code": device["user_code"],
            "poll_interval": int(device["interval"]),
        }

    @classmethod
    async def check_connection(cls, *, flow_id: str) -> CompletedConnect | None:
        key = f"{CONNECT_PENDING_PREFIX}{flow_id}"
        pending = await get_client().get(key)
        if not pending:
            raise exceptions.ConnectError("This connect attempt expired. Start it again.")
        device = json.loads(pending)

        try:
            async with httpx.AsyncClient(timeout=_TOKEN_REQUEST_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    "https://auth.openai.com/api/accounts/deviceauth/token",
                    json={
                        "device_auth_id": device["device_auth_id"],
                        "user_code": device["user_code"],
                    },
                )
        except httpx.HTTPError as error:
            raise exceptions.ConnectError("The request to OpenAI failed. Try again.") from error
        # OpenAI answers 403 or 404 until the operator approves.
        if response.status_code in (403, 404):
            return
        if response.status_code != 200:
            raise exceptions.ConnectError(
                f"OpenAI rejected the device code (HTTP {response.status_code}). Try again."
            )

        await get_client().delete(key)
        approval = response.json()
        return await cls._complete(
            code=approval["authorization_code"],
            verifier=approval["code_verifier"],
            account_id=device["account_id"],
        )

    @classmethod
    async def exchange(
        cls, *, code: str, verifier: str
    ) -> tuple[dict, str | None, datetime | None]:
        grant = await post_token(
            cls._TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "client_id": cls._CLIENT_ID,
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": cls.redirect_uri,
            },
            form=True,
        )
        access = grant["access_token"]
        claims = jwt_claims(access) or {}
        auth = claims.get(OPENAI_AUTH_CLAIM) or {}
        profile = claims.get(_OPENAI_PROFILE_CLAIM) or {}
        payload = {
            "OPENAI_API_KEY": None,
            "tokens": {
                "access_token": access,
                "refresh_token": grant["refresh_token"],
                "id_token": grant.get("id_token"),
                "account_id": auth.get("chatgpt_account_id"),
            },
            "last_refresh": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        return payload, profile.get("email"), None

    @classmethod
    def _apply_refresh(cls, data: dict, grant: dict, now: datetime) -> datetime | None:
        if access := grant.get("access_token"):
            tokens = data["tokens"]
            tokens["access_token"] = access
            if grant.get("refresh_token"):
                tokens["refresh_token"] = grant["refresh_token"]
            if grant.get("id_token"):
                tokens["id_token"] = grant["id_token"]
            data["last_refresh"] = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
            return jwt_expiry(access)
        raise ValueError("refresh response had no access_token")

    @classmethod
    def _usage_request(cls, token: CodexToken) -> ProviderRequest:
        return ProviderRequest(_CODEX_USAGE_URL, cls.chatgpt_headers(token))

    @classmethod
    def chatgpt_headers(cls, token: CodexToken) -> dict:
        headers = {
            "Authorization": f"Bearer {token.access_token}",
            "User-Agent": _CODEX_USER_AGENT,
        }
        if token.account_id:
            headers["ChatGPT-Account-Id"] = token.account_id
        return headers

    @classmethod
    def _parse_usage(cls, raw: str) -> ParsedUsage:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return ParsedUsage(ok=False, error="unparseable", raw=raw)
        if not isinstance(data, dict) or "rate_limit" not in data:
            return ParsedUsage(ok=False, error="unexpected_payload", raw=raw)
        plan = data.get("plan_type") if isinstance(data.get("plan_type"), str) else None
        try:
            five_hour, weeks = _codex_windows(data)
            spend = (data.get("spend_control") or {}).get("individual_limit")
            if not five_hour and not weeks and spend:
                # Group-based spend controls replace the rate-limit windows;
                # their weeks-long quota cycle makes it a weekly window.
                weeks = (
                    ParsedMetric(
                        percent_left=max(0, min(100, round(100 - spend["used_percent"]))),
                        resets_at=datetime.fromtimestamp(spend["reset_at"], tz=UTC),
                    ),
                )
            unavailable_models = {
                model: ensure_utc(datetime.fromisoformat(usage["available_at"]))
                for model, usage in (data.get("model_usage") or {}).items()
                if not usage["available"] and usage["available_at"]
            }
        except (AttributeError, KeyError, TypeError, ValueError):
            return ParsedUsage(ok=False, error="unexpected_payload", plan_tier=plan, raw=raw)
        if not five_hour and not weeks:
            # Business/enterprise accounts with unlimited credits carry
            # ``rate_limit: null`` — no windows is the expected shape, not
            # a parse failure. Report permanently-full buckets.
            credits = data.get("credits")
            if isinstance(credits, dict) and credits.get("unlimited"):
                full = ParsedMetric(percent_left=100, resets_at=None)
                return ParsedUsage(
                    ok=True,
                    plan_tier=plan,
                    five_hour=full,
                    weeks=(full,),
                    unavailable_models=unavailable_models,
                    unlimited=True,
                    raw=raw,
                )
            return ParsedUsage(ok=False, error="parse_failed", plan_tier=plan, raw=raw)
        rate_limit = data["rate_limit"] or {}
        main_limit_reached = rate_limit.get("limit_reached")
        if not isinstance(main_limit_reached, bool):
            allowed = rate_limit.get("allowed")
            main_limit_reached = not allowed if isinstance(allowed, bool) else None
        return ParsedUsage(
            ok=True,
            main_limit_reached=main_limit_reached,
            plan_tier=plan,
            five_hour=five_hour,
            weeks=weeks,
            unavailable_models=unavailable_models,
            raw=raw,
        )

    @classmethod
    async def refresh_catalog(
        cls, session: AsyncSession, credential: VaultSecret | None = None
    ) -> list[ProviderCatalog]:
        """Store the lists, and what their models cost: Codex reports tokens and no cost. A
        failed fetch logs and keeps the stored ones."""
        catalogs = await super().refresh_catalog(session, credential)
        if catalogs:
            try:
                prices = await cls.fetch_prices()
            except exceptions.CatalogError as exc:
                logger.warning("price refresh for %s failed: %s", cls.id, exc.tag)
            else:
                for catalog in catalogs:
                    catalog.prices = prices
        return catalogs

    @classmethod
    async def fetch_prices(cls) -> dict[str, dict]:
        """What Models.dev lists as the cost of each model, by the model's ID. A model with no
        price for its input or its output is not in the result."""
        raw = await read_catalog(MODELS_DEV_URL, {})
        try:
            return {
                model_id: model["cost"]
                for model_id, model in json.loads(raw)[cls.id]["models"].items()
                if {"input", "output"} <= model.get("cost", {}).keys()
            }
        except json.JSONDecodeError as exc:
            raise exceptions.CatalogError("unparseable") from exc
        except (AttributeError, KeyError, TypeError) as exc:
            raise exceptions.CatalogError("unexpected_payload") from exc

    @classmethod
    def _catalog_request(cls, subscription: VaultSecret | None, key: str | None) -> ProviderRequest:
        if not subscription:
            return ProviderRequest(_OPENAI_MODELS_URL, {"Authorization": f"Bearer {key}"})
        # ChatGPT gives each Codex version its own list, and refuses a model that is not in
        # the list of the Codex that asks. So the catalog asks for the toolchain's Codex.
        toolchain = files("druks.sandbox") / "toolchain" / "package.json"
        version = json.loads(toolchain.read_text())["dependencies"]["@openai/codex"]
        return ProviderRequest(
            f"https://chatgpt.com/backend-api/codex/models?client_version={version}",
            cls.chatgpt_headers(cls.load_token(subscription)),
        )

    @classmethod
    def _parse_catalog(cls, raw: str, *, billing: str) -> tuple[dict, ...]:
        try:
            if billing == "api_key":
                models = tuple(
                    {"id": f"{cls.id}/{model['id']}", "label": model["id"]}
                    for model in json.loads(raw)["data"]
                    if _OPENAI_CHAT_MODEL.match(model["id"])
                    and not any(marker in model["id"] for marker in _OPENAI_NON_CHAT_MARKERS)
                )
            else:
                models = tuple(
                    {
                        "id": f"{cls.id}/{model['slug']}",
                        "label": model.get("display_name") or model["slug"],
                        "efforts": [
                            level["effort"]
                            for level in model.get("supported_reasoning_levels") or []
                        ],
                        "minimal_client_version": model.get("minimal_client_version"),
                    }
                    for model in json.loads(raw)["models"]
                    if model.get("visibility") == "list"
                )
        except json.JSONDecodeError as exc:
            raise exceptions.CatalogError("unparseable") from exc
        except (KeyError, TypeError, AttributeError) as exc:
            raise exceptions.CatalogError("unexpected_payload") from exc
        if models:
            return models
        # A 200 with nothing selectable is what a stale-low client_version
        # produces — never let it read as "no models".
        raise exceptions.CatalogError("empty_list")


def _codex_windows(usage: dict) -> tuple[ParsedMetric | None, tuple[ParsedMetric, ...]]:
    """The binding five-hour window and every weekly window in provider order.

    A window's declared length names it, not the slot it arrives in.
    """
    rate_limits = [(None, usage["rate_limit"] or {})]
    for metered in usage.get("additional_rate_limits") or []:
        rate_limits.append((metered["limit_name"], metered["rate_limit"] or {}))

    five_hour, weekly = [], []
    for model, rate_limit in rate_limits:
        for slot in ("primary_window", "secondary_window"):
            block = rate_limit.get(slot)
            if not block:
                continue
            window = ParsedMetric(
                percent_left=max(0, min(100, round(100 - block["used_percent"]))),
                resets_at=datetime.fromtimestamp(block["reset_at"], tz=UTC),
                model=model,
                is_reserve=model == OpenAiProvider.reserve_limit_name,
            )
            if block["limit_window_seconds"] >= _WEEKLY_WINDOW_MINIMUM_SECONDS:
                weekly.append(window)
            else:
                five_hour.append(window)
    return ParsedMetric.binding(five_hour), tuple(weekly)
