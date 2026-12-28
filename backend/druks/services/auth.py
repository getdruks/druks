"""How a service authenticates. A service declares one nested class named ``Authentication``,
found by name like ``Settings``. It lists the methods that connect the service once for
everyone, held one at a time, and the client people sign in through, as instances configured
by keyword, and it carries the provider's authentication behavior as classmethods."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar

import httpx
from pydantic import Field, SecretStr
from pydantic.fields import FieldInfo

from druks.mcp.constants import BEARER_HEADER
from druks.secrets.exceptions import MissingSecretError
from druks.secrets.models import VaultSecret

from . import oauth
from .exceptions import OauthExchangeError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .base import Service


@dataclass(frozen=True, kw_only=True)
class Method:
    """A method that a service authenticates with. ``fields`` are what the operator pastes."""

    @property
    def fields(self) -> dict[str, tuple[type, FieldInfo]]:
        return {}


@dataclass(frozen=True, kw_only=True)
class ApiKey(Method):
    """A pasted key, sent the way the provider takes it. A box's secrets proxy sends the
    ``Authorization`` value that ``Authentication.get_authorization`` makes of it, unless the
    card names ``header``, another request header that the provider reads the key from alone:
    ``header="x-api-key"`` sends the key alone in ``x-api-key``."""

    header: str = ""

    @property
    def fields(self) -> dict[str, tuple[type, FieldInfo]]:
        return {"api_key": (SecretStr, Field(title="API key"))}


@dataclass(frozen=True, kw_only=True)
class Jwt(Method):
    """An app's private key. The service signs a JWT with it and mints its own tokens."""

    @property
    def fields(self) -> dict[str, tuple[type, FieldInfo]]:
        return {
            "private_key": (
                SecretStr,
                Field(title="Private key (PEM)", json_schema_extra={"multiline": True}),
            )
        }


@dataclass(frozen=True, kw_only=True)
class Client(Method):
    """An OAuth client at the provider, with the endpoints people sign in through."""

    # An endpoint can name a field of the card in braces, filled from the stored card.
    authorization_endpoint: str
    token_endpoint: str
    # Where a Disconnect revokes the grant at the provider (RFC 7009); empty, the
    # grant ends only in Druks.
    revocation_endpoint: str = ""
    # HTTP Basic on the token endpoint; False sends the secret in the body.
    basic_auth: bool = False
    # The provider's consent-query quirks — Google grants a refresh token
    # only with access_type=offline and prompt=consent.
    extra_authorize_params: dict[str, str] = field(default_factory=dict)
    # The endpoint that returns the signed-in account's facts;
    # identity_scopes join the consent ask.
    identity_endpoint: str = ""
    identity_scopes: tuple[str, ...] = ()
    # The identity fact that names the provider account — "sub" for Google,
    # "subject" for GitHub. When set, people sign in through the client, and a fresh
    # sign-in that matches an existing connection for the same owner updates that row.
    identity_key: str = ""
    # False when the service knows a person by one account: a new sign-in ends the
    # other sign-ins of the person at the service.
    multiple_accounts: bool = True
    # The names that a manifest file writes in ``access`` for a sign-in to this service,
    # each with the scopes of the provider that it asks for.
    access: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # False when the provider puts each scope of the grant into each token.
    supports_narrow_tokens: bool = True

    def get_scopes(self, entries: "Iterable[str]") -> tuple[str, ...]:
        """The scopes of the provider behind the entries that a file writes in
        ``access``, each a service, a dot, and a name. An entry with no name asks for
        no scope."""
        names = [entry.partition(".")[2] for entry in entries]
        return tuple(dict.fromkeys(scope for name in names if name for scope in self.access[name]))

    @property
    def fields(self) -> dict[str, tuple[type, FieldInfo]]:
        return {
            "client_id": (str, Field(title="Client ID")),
            "client_secret": (SecretStr, Field(title="Client secret")),
        }


@dataclass(frozen=True, kw_only=True)
class Oauth(Client):
    """The service's OAuth app. Druks acts with the grant its install returns. A box's secrets
    proxy sends the access token of the grant as ``Authorization: Bearer <token>``, unless the
    card names ``header``, another request header that the provider reads the token from:
    ``header="x-api-key"`` sends the token alone in ``x-api-key``."""

    # Query parameters of the install request, such as Slack's bot scope.
    install_params: dict[str, str] = field(default_factory=dict)
    header: str = ""


@dataclass(frozen=True, kw_only=True)
class SignIn(Client):
    """An OAuth client people only sign in through. Druks never acts with it."""


# The names a service gives its methods, and the kind each holds.
METHODS: dict[str, type[Method]] = {
    "api_key": ApiKey,
    "jwt": Jwt,
    "oauth": Oauth,
    "sign_in": SignIn,
}


class Authentication:
    """The defaults of a service's authentication. A service's own ``Authentication`` names
    its methods and overrides what its provider does differently."""

    service: ClassVar["type[Service]"]
    api_key: ClassVar[ApiKey | None] = None
    jwt: ClassVar[Jwt | None] = None
    oauth: ClassVar[Oauth | None] = None
    sign_in: ClassVar[SignIn | None] = None

    @classmethod
    def get_shared_methods(cls) -> list[tuple[str, Method]]:
        """The methods that connect the service once for everyone, in the card's order."""
        methods = (("api_key", cls.api_key), ("jwt", cls.jwt), ("oauth", cls.oauth))
        return [(name, method) for name, method in methods if method]

    @classmethod
    def get_connected_method(cls, row: VaultSecret, grant: VaultSecret | None) -> str | None:
        """The name of the method that the card ``row`` is connected with now: a pasted method
        whose secrets are on the card, or ``oauth`` with a live ``grant``. A card that takes a
        key or a sign-in client is connected with ``sign_in`` while it holds the client."""
        if cls.has_key_or_sign_in() and row.identity.get("client_id"):
            return "sign_in"
        for name, method in cls.get_shared_methods():
            if name == "oauth":
                if grant and grant.is_live:
                    return name
            elif all(field_name in row.secrets for field_name in method.fields):
                return name

    @classmethod
    def is_connected(cls, row: VaultSecret | None, grant: VaultSecret | None) -> bool:
        """Whether the card ``row`` holds what the service acts with. A service that only
        signs people in is connected by its card."""
        return bool(row) and (
            not cls.get_shared_methods() or bool(cls.get_connected_method(row, grant))
        )

    @classmethod
    def has_install(cls) -> bool:
        """Whether an admin approves the service's app at the provider: the install of an
        OAuth app, or an install page of the provider's own."""
        return bool(
            cls.oauth
            or cls.get_install_endpoint.__func__ is not Authentication.get_install_endpoint.__func__
        )

    @classmethod
    def get_install_url(cls, row: VaultSecret | None) -> str:
        """The route that starts the install. Empty until the card ``row`` holds the client
        that the install signs in through, or when the service has no install."""
        if row and row.identity.get("client_id") and cls.has_install():
            return f"/api/oauth/{cls.service.slug}/install"
        return ""

    @classmethod
    def get_methods(cls) -> list[tuple[str, Method]]:
        """Every method, the shared ones first, then the sign-in client."""
        return cls.get_shared_methods() + ([("sign_in", cls.sign_in)] if cls.sign_in else [])

    @classmethod
    def get_client(cls) -> Client | None:
        """The one OAuth client of the service: its app, or the client people sign in through."""
        return cls.oauth or cls.sign_in

    @classmethod
    def has_sign_in(cls) -> bool:
        """Whether people sign in through the service's client: it names the identity fact that
        tells them apart."""
        client = cls.get_client()
        return bool(client and client.identity_key)

    @classmethod
    def has_key_or_sign_in(cls) -> bool:
        """Whether the card takes either an API key or a sign-in client."""
        return bool(cls.api_key and cls.sign_in)

    @classmethod
    def get_authority(cls) -> str:
        """Where this service's people sign in: the authority that their sign-ins record."""
        raise NotImplementedError

    @classmethod
    def get_authorization(cls, login: VaultSecret) -> str:
        """The ``Authorization`` value of the connected row: the API key as a bearer token. The
        default account sends it to the server at ``mcp_host``, and a box sends it to ``host``
        unless ``api_key`` names another header. Override for a provider that takes the key
        otherwise, such as after another word or with Basic auth."""
        return f"Bearer {login.secrets['api_key']}"

    @classmethod
    async def get_identity(cls, access_token: str) -> dict:
        """The signed-in account's facts, read from the client's ``identity_endpoint``.
        Override when the provider needs a different call."""
        client = cls.get_client()
        if client and client.identity_endpoint:
            return await oauth.fetch_identity(client.identity_endpoint, access_token)
        return {}

    @classmethod
    def get_consent_query(cls, scopes: tuple[str, ...]) -> dict[str, str]:
        """The consent query that asks for ``scopes``. Override for a provider that
        names or joins them differently."""
        return {"scope": " ".join(scopes)}

    @classmethod
    def read_grant(cls, tokens: dict) -> dict:
        """The grant in the token endpoint's answer: its access token, its refresh
        token, and its scopes. Override for a provider that shapes the answer
        differently. A grant whose refresh token is empty is one access token that
        never expires."""
        if not tokens.get("refresh_token"):
            raise OauthExchangeError(
                cls.service.slug,
                "the authorization server granted no refresh token; druks needs offline access",
                context={},
            )
        return {
            "access_token": tokens["access_token"],
            "refresh_token": tokens["refresh_token"],
            "scopes": tokens.get("scope", "").split(),
        }

    @classmethod
    def is_grant_revoked(cls, response: httpx.Response) -> bool:
        """Whether the token endpoint's answer to a refresh says the provider revoked
        the grant. Override for a provider that reports it otherwise than RFC 6749."""
        return oauth.is_grant_revoked(response)

    @classmethod
    async def post_token(
        cls,
        http: httpx.AsyncClient,
        token_endpoint: str,
        data: dict,
        *,
        client_id: str,
        client_secret: str,
        basic_auth: bool,
        headers: dict[str, str],
    ) -> httpx.Response:
        """The token endpoint's answer to ``data``, the form of a code exchange or of a
        refresh, as RFC 6749 shapes it. Override for a provider that takes another request
        or gives another answer."""
        return await oauth.post_token(
            http,
            token_endpoint,
            data,
            client_id=client_id,
            client_secret=client_secret,
            basic_auth=basic_auth,
            headers=headers,
        )

    @classmethod
    async def get_install_endpoint(cls) -> str:
        """Where the install of the service's app starts: its authorize endpoint. Override for
        a provider with an install page of its own."""
        return cls.oauth.authorization_endpoint if cls.oauth else ""

    @classmethod
    async def complete_install(cls, tokens: dict) -> dict | None:
        """Record what the install proves. When the grant keeps other secrets than the access
        token of ``tokens``, return them. The default records nothing."""

    @classmethod
    async def issue_token(
        cls,
        resources: tuple[str, ...] = (),
        *,
        name: str = "",
        access: str = "",
        sign_in: VaultSecret | None = None,
    ) -> tuple[str, datetime | None]:
        """The token a sandbox fetches under ``name``, and its expiry. ``name`` is
        ``<slug>_<field>`` for a pasted field. The API key comes as the rest of its
        ``get_authorization`` value after the word that ``get_auth`` gives the box, unless
        ``api_key`` names a header of its own. Under any other name it is the installed app's
        access token. With no such token, a field that the row lacks raises
        ``MissingSecretError``, and any other name gives the one secret the row holds.
        Override for a provider that mints a token per resource, or a token of the
        person of ``sign_in`` at the level ``access``. The default has no levels, so it
        refuses a ``sign_in``."""
        if sign_in:
            raise MissingSecretError(
                f"{cls.service.slug} issues no token of a person at the level '{access}'. "
                "Remove 'access' from the entry of the sign-in."
            )
        row = await cls.service.get()
        field_name = name.removeprefix(f"{cls.service.slug}_")
        if field_name in row.secrets:
            if cls.api_key and field_name in cls.api_key.fields and not cls.api_key.header:
                # The box entry holds the word, so the box fetches only what follows it.
                return cls.get_authorization(row).rpartition(" ")[2], None
            return row.secrets[field_name], None
        if cls.oauth and (grant := await cls.service.get_grant()):
            client = await cls.service.get_oauth_client()
            return await client.get_access_token(grant.session, connection=grant)
        if field_name in vars(cls.service.fields):
            raise MissingSecretError(
                f"The card of {cls.service.slug} holds no '{field_name}'. Paste it "
                "in Settings → Connections."
            )
        if len(row.secrets) != 1:
            raise MissingSecretError(
                f"{cls.service.slug} holds {len(row.secrets)} secrets. Name the field."
            )
        [secret] = row.secrets.values()
        return secret, None

    @classmethod
    def get_auth(cls, name: str, row: VaultSecret) -> tuple[str, str]:
        """The request header that a box's secrets proxy puts the secret under ``name`` in, and
        the word before the secret there, both empty for ``Authorization: Bearer``. A pasted
        key goes alone in the header that ``api_key`` names, else in ``Authorization`` after
        the word that starts the ``get_authorization`` value of ``row``. The token of the
        installed app goes alone in the header that ``oauth`` names."""
        field_name = name.removeprefix(f"{cls.service.slug}_")
        if cls.api_key and field_name in cls.api_key.fields:
            if cls.api_key.header:
                return cls.api_key.header, ""
            if field_name in row.secrets:
                return BEARER_HEADER, cls.get_authorization(row).rpartition(" ")[0]
        if cls.oauth and field_name not in vars(cls.service.fields):
            # Under a name that is no field of the card, a box holds the installed app's token.
            return cls.oauth.header, ""
        return "", ""
