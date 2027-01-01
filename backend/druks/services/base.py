import logging
import re
import sys
from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar, Self

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from pydantic.fields import FieldInfo
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.apps.base import NAME_RE
from druks.apps.settings import field_kind, field_multiline, get_redacted_problems
from druks.db import db_session
from druks.durable.datastructures import Subject
from druks.durable.engine import autocommit_session
from druks.durable.schemas import SubjectSummary
from druks.mcp.models import McpServer
from druks.models import Base
from druks.registry import (
    app_registry,
    iter_apps,
    service_registry,
    workflow_registry,
)
from druks.secrets.constants import TOKEN_MIN_TTL_SECONDS
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.webhooks.deliveries import clear_refusal

from . import auth
from .constants import NO_SIGN_IN_CLIENT
from .exceptions import (
    ServiceConnectError,
    ServiceDisabledError,
    ServiceManagedError,
    ServiceNotConnectedError,
    ServiceStoppedError,
)
from .health import clear_stop
from .oauth import OauthClient
from .resources import Resource

if TYPE_CHECKING:
    from druks.sandbox.host import Host

logger = logging.getLogger(__name__)

# GoogleCalendar -> google_calendar, HTTPServer -> http_server.
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


@dataclass(frozen=True, slots=True, init=False)
class Connection(Subject):
    """One signed-in provider account. ``get_access_token`` and ``disconnect``
    act on this sign-in only. ``prepare_sandbox`` also gets the service's own row as
    one, with no account.

    A sign-in is also what a run can be about, as ``subject = Connection`` says. Its id
    is the id of its vault row, and it shows itself by its login. It belongs to the
    account that signed in, so only that account sees a run on it. ``row.apps`` names
    the apps and the Workflow files that this person lets run on it.

    A run can also be about one item of the sign-in, such as an email, which ``item``
    names by its key. The id is then ``<id of the vault row>/<key>``, and Druks saves
    nothing of the item."""

    # No app package holds this module, so the class names the app that defines it.
    subject_app: ClassVar[str] = "core"

    service: "type[Service]"
    row: VaultSecret
    item: str | None

    def __init__(self, service: "type[Service]", row: VaultSecret, item: str | None = None) -> None:
        # The class is frozen, as each subject is.
        object.__setattr__(self, "id", f"{row.id}/{item}" if item else row.id)
        object.__setattr__(self, "service", service)
        object.__setattr__(self, "row", row)
        object.__setattr__(self, "item", item)

    def __str__(self) -> str:
        return self.item or self.login or self.id

    @classmethod
    async def get_or_none(cls, id: str) -> Self | None:
        """The sign-in of a person with the id ``id``, or the item of one, to a service
        that is on. A revoked sign-in keeps its row, so a run on it still shows its login."""
        row_id, _, item = id.partition("/")
        row = await db_session().get(VaultSecret, row_id)
        is_sign_in = row and row.kind == SecretKind.OAUTH and row.account_id
        if is_sign_in and (service := service_registry.get(row.audience_name)):
            return cls(service, row, item or None)

    @classmethod
    async def list_summaries(cls, account: Account | None) -> list[SubjectSummary]:
        """The live sign-ins of the caller, which are the only ones that the caller sees."""
        return [
            cls(service, row).get_summary()
            for row in await VaultSecret.list_owned_by(db_session(), account and account.id)
            if row.is_live and (service := service_registry.get(row.audience_name))
        ]

    @classmethod
    def is_owned_by(
        cls, subject_id: ColumnElement[str], account: Account | None
    ) -> ColumnElement[bool]:
        """Whether ``subject_id`` names a sign-in of ``account`` or an item of that sign-in."""
        owned_ids = select(VaultSecret.id).where(VaultSecret.account_id == (account and account.id))
        return func.split_part(subject_id, "/", 1).in_(owned_ids)

    @property
    def scopes(self) -> list[str] | None:
        return self.row.scopes

    @property
    def account_id(self) -> str | None:
        return self.row.account_id

    @property
    def owner_id(self) -> str | None:
        return self.row.account_id

    @property
    def login(self) -> str:
        """How a person names this sign-in: its login at the provider, or else its email.
        Empty when the provider gives neither."""
        profile = self.service.get_profile(self.row.identity)
        return profile.get("login") or profile.get("email") or ""

    @property
    def connected_at(self):
        return self.row.updated_at

    async def get_access_token(
        self, scopes: tuple[str, ...] = (), min_ttl_seconds: float = TOKEN_MIN_TTL_SECONDS
    ) -> str:
        client = await self.service.get_oauth_client()
        token, _ = await client.get_access_token(
            db_session(), connection=self.row, scopes=scopes, min_ttl_seconds=min_ttl_seconds
        )
        return token

    async def get_auth(self) -> "SignInAuth":
        """The ``auth`` of an ``httpx`` client that calls the provider as this sign-in."""
        return SignInAuth(self, await self.get_access_token())

    async def disconnect(self) -> None:
        await self.row.revoke("user")


class BearerAuth(httpx.Auth):
    """Sends one token with each request."""

    def __init__(self, token: str) -> None:
        self.token = token

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


class SignInAuth(httpx.Auth):
    """Sends the access token of ``connection`` with each request. A provider can refuse the
    token before its expiry, for example because the person removed the access of Druks
    there. The request then goes again with a new token. When the provider refuses the
    refresh too, the sign-in ends, Druks tells its person, and the request raises
    ``SignedOutError``."""

    def __init__(self, connection: Connection, access_token: str) -> None:
        self.connection = connection
        self.access_token = access_token

    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self.access_token}"
        response = yield request
        if response.status_code == 401:
            self.access_token = await self.renew_access_token()
            request.headers["Authorization"] = f"Bearer {self.access_token}"
            yield request

    async def renew_access_token(self) -> str:
        # The session that made the client can be closed when the client sends a request.
        async with autocommit_session() as session:
            row = await session.get(VaultSecret, self.connection.row.id)
            await VaultSecret.revoke_tokens(session, Audience.oauth(row.id))
            return await Connection(self.connection.service, row).get_access_token()


@dataclass(frozen=True)
class ServiceField:
    """One field of a service's ``Settings``, named before any value exists:
    ``Acme.fields.api_key``. An agent lists a secret field in ``secrets`` to
    hold it in its sandbox."""

    service: "type[Service]"
    name: str

    @property
    def is_secret(self) -> bool:
        return field_kind(self.service.settings_model.model_fields[self.name]) == "secret"

    @property
    def secret_name(self) -> str:
        """The sandbox's name for the secret. Its variable is this name in upper
        case, and the issuer reads the field back out of it."""
        return f"{self.service.slug}_{self.name}"


class ScopedService:
    """A service seen through the declared scopes of one app or one Workflow file
    (``gmail = Gmail.with_scopes("gmail.readonly")``). The declaration
    feeds the consent union; the handle reads the connections that grant
    it. ``is_allowed_by_person`` says that the app takes a sign-in of a person only
    when that person lets the app run on it. ``is_shared`` says that the app shows what
    it takes from such a sign-in to each person who can use the app."""

    def __init__(
        self,
        service: "type[Service]",
        scopes: tuple[str, ...],
        *,
        is_allowed_by_person: bool = False,
        is_shared: bool = False,
    ) -> None:
        self.service = service
        self.scopes = scopes
        self.is_allowed_by_person = is_allowed_by_person
        self.is_shared = is_shared

    def __set_name__(self, owner: type, name: str) -> None:
        self.owner = owner
        self.name = name

    @property
    def label(self) -> str:
        return f"{self.owner.name}.{self.name}"

    @property
    def connect_url(self) -> str:
        """Where an operator connects an account to this service. The provider
        sends them back to the app."""
        return f"/api/oauth/{self.service.slug}/connect?next=/{self.owner.name}"

    async def list_for_account(self, account: Account) -> list[Connection]:
        return await self.service.list_for_account(account)

    async def get(self, connection_id: str) -> Connection | None:
        row = await db_session().get(VaultSecret, connection_id)
        if (
            row
            and row.kind == SecretKind.OAUTH
            and row.audience == Audience.service(self.service.slug)
            and not row.revoked_at
        ):
            return Connection(self.service, row)


class Service:
    """The appliance's own identity at an external provider — one per service,
    declared by the code that consumes it. Subclass in a ``services`` module
    with an inner ``Settings`` model; the platform renders the connect card,
    verifies and stores the paste, and reports doctor state, all from the
    declaration. Read back through the same class:
    ``Gmail.get().secrets["client_secret"]``.

    Used as a class, never instantiated — the same install-singleton shape as
    ``App``.
    """

    # Keys the service_identities row and the connect wire. Druks derives it
    # from the class name. Set it only to keep the key after a class rename.
    slug: ClassVar[str]
    # The connect card's heading. Druks derives it from the slug. Set it only when the
    # provider writes its name another way, as ``GitHub`` does.
    title: ClassVar[str]
    # What the service gives Druks. Every person who opens Services reads it.
    description: ClassVar[str] = ""
    # The URL of the page that says how to connect the service. A managed card has nothing
    # to paste, so it does not link to it.
    docs: ClassVar[str] = ""
    # Whether doctor fails when this service is not connected.
    required: ClassVar[bool] = True
    # How the service authenticates: its nested ``Authentication``, found by name like
    # ``Settings``, names its methods and carries the provider's behavior. See ``auth``.
    Authentication: ClassVar[type[auth.Authentication]] = auth.Authentication
    # What the connected row is in the vault: an App key when the service has a ``jwt``.
    secret_kind: ClassVar[SecretKind] = SecretKind.STATIC
    # True marks a shared provider base. It never registers; its subclasses do.
    abstract: ClassVar[bool] = False
    settings_model: ClassVar[type[BaseModel]]
    # The ``Settings`` fields by name, each a ``ServiceField``.
    fields: ClassVar[SimpleNamespace]
    resources: ClassVar[dict[str, type[Resource]]]
    # The one host a sandbox may send this service's secrets to. The secrets
    # proxy swaps a placeholder for the secret on requests to it only. A host that
    # depends on the card names the fields of the card in braces, as
    # ``{company_domain}.pipedrive.com`` does, and ``get_host`` fills them.
    host: ClassVar[str] = ""
    # The host of the MCP server that this identity also signs in to. That
    # server uses the service's credential instead of registering its own client.
    mcp_host: ClassVar[str] = ""
    # The app that the create page registers at the provider. A service with one
    # offers that page on its card; without one, the person pastes credentials.
    manifest: ClassVar[dict] = {}
    # The field of a method that the provider also signs its events with, such as the
    # secret of an OAuth app. When Druks refuses an event, Settings → Connections asks
    # for it and for the secrets that no method owns.
    webhook_secret_stored_in: ClassVar[str | None] = None
    # The inputs of the drawing that the shell has of an account of this service, such as
    # a post, each with the types of field that can fill it. A field of a manifest file
    # that holds accounts of the service names its fields for them in ``preview``.
    preview_inputs: ClassVar[dict[str, tuple[str, ...]]] = {}

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "name" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} declares a `name`. A service keys by `slug`, "
                "derived from the class name. Drop `name` or set `slug`."
            )
        if cls.__dict__.get("abstract"):
            if "slug" in cls.__dict__:
                raise TypeError(
                    f"{cls.__name__} sets both `abstract` and `slug`. An abstract "
                    "base never registers. Drop one."
                )
            return
        if "slug" in cls.__dict__:
            slug = cls.__dict__["slug"]
        else:
            slug = _CAMEL_BOUNDARY.sub("_", cls.__name__).lower()
        if not NAME_RE.match(slug):
            raise TypeError(
                f"service slug {slug!r} must match {NAME_RE.pattern!r}. It keys the "
                "service_identities row and the connect wire."
            )
        settings_base = getattr(cls, "Settings", None)
        if not settings_base:
            settings_base = create_model(f"{cls.__name__}Settings")
        if not isinstance(settings_base, type) or not issubclass(settings_base, BaseModel):
            raise TypeError(f"{cls.__name__}.Settings must be a pydantic model")
        authentication = cls.__dict__.get("Authentication")
        if not authentication:
            # Each service gets a class of its own, so ``service`` points at it alone.
            authentication = type("Authentication", (cls.Authentication,), {})
        if not (
            isinstance(authentication, type) and issubclass(authentication, auth.Authentication)
        ):
            raise TypeError(f"{cls.__name__}.Authentication must subclass auth.Authentication")
        for name, kind in auth.METHODS.items():
            method = getattr(authentication, name, None)
            if method and not isinstance(method, kind):
                raise TypeError(
                    f"{cls.__name__}.Authentication.{name} must be an auth.{kind.__name__}"
                )
        for name, value in vars(authentication).items():
            if isinstance(value, auth.Method) and name not in auth.METHODS:
                raise TypeError(
                    f"{cls.__name__}.Authentication names a method {name!r}; "
                    f"the names are {', '.join(auth.METHODS)}"
                )
        if authentication.oauth and authentication.sign_in:
            raise TypeError(f"{cls.__name__}.Authentication declares both oauth and sign_in")
        client = authentication.get_client()
        if client and client.identity_endpoint and not client.identity_key:
            raise TypeError(f"{cls.__name__} declares identity_endpoint without identity_key")
        reads_identity = client and (
            client.identity_endpoint
            or authentication.get_identity.__func__ is not auth.Authentication.get_identity.__func__
        )
        if client and client.identity_key and not reads_identity:
            raise TypeError(
                f"{cls.__name__} declares identity_key without identity_endpoint; "
                "declare it or override get_identity"
            )
        authentication.service = cls
        cls.Authentication = authentication
        cls.secret_kind = SecretKind.APP_KEY if authentication.jwt else SecretKind.STATIC
        # The card: ``Settings``, then each method's fields. With two shared methods, each is
        # pasted whole or left out. So are the key and the sign-in client of a card that takes
        # one of the two.
        is_exclusive = len(authentication.get_shared_methods()) > 1
        has_key_or_sign_in = authentication.has_key_or_sign_in()
        pieces: dict = {}
        for name, method in authentication.get_methods():
            for field_name, (annotation, info) in method.fields.items():
                if field_name in pieces or field_name in settings_base.model_fields:
                    raise TypeError(f"{cls.__name__} declares the field {field_name!r} twice")
                if has_key_or_sign_in or (is_exclusive and name != "sign_in"):
                    pieces[field_name] = (
                        annotation | None,
                        FieldInfo.merge_field_infos(info, default=None),
                    )
                else:
                    pieces[field_name] = (annotation, info)
        # A registered service is concrete even under an abstract base.
        cls.abstract = False
        cls.slug = slug
        if "title" not in cls.__dict__:
            cls.title = slug.replace("_", " ").title()
        cls.settings_model = create_model(
            f"{cls.__name__}Settings", __base__=settings_base, **pieces
        )
        cls.fields = SimpleNamespace(
            **{name: ServiceField(cls, name) for name in cls.settings_model.model_fields}
        )
        stored_in = cls.webhook_secret_stored_in
        if stored_in and stored_in not in cls.settings_model.model_fields:
            raise TypeError(
                f"{cls.__name__}.webhook_secret_stored_in names {stored_in!r}. Name a field "
                "of the card."
            )
        cls.resources = {}
        for value in vars(cls).values():
            if isinstance(value, type) and issubclass(value, Resource):
                value.service = cls
                cls.resources[value.slug] = value
        service_registry.register(cls)

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Identity facts proven against the live provider, merged into the
        stored ``identity``. Receives an instance of the subclass's own
        ``Settings``. Raise ``ServiceConnectError`` to reject the paste; the
        default accepts it and proves nothing. Druks also calls it once a day with the
        stored card. Raise ``ServiceStoppedError`` when the provider says that the
        credential cannot act, and the service then shows as stopped."""
        return {}

    @classmethod
    async def list_granted_accounts(cls) -> dict[str, str]:
        """The accounts at the provider that the person who installed the service granted
        to Druks: the name of each account by its ID, in a stable order. A service that has
        such accounts overrides this method. A field of a manifest file that is typed with
        the service holds the ID of one of them."""
        return {}

    @classmethod
    def has_granted_accounts(cls) -> bool:
        """Whether an install of the service grants Druks accounts at the provider."""
        return cls.list_granted_accounts.__func__ is not Service.list_granted_accounts.__func__

    @classmethod
    def connect_fields(cls) -> list[dict]:
        """The connect form's fields, read off ``Settings`` — what the card
        renders and the wire serves, in the settings-form field vocabulary."""
        return [
            {
                "name": name,
                "label": field.title or name,
                "help": field.description or "",
                "type": field_kind(field),
                "multiline": field_multiline(field),
                "is_required": field.is_required(),
            }
            for name, field in cls.settings_model.model_fields.items()
        ]

    @classmethod
    def get_create_url(cls) -> str:
        """The page that creates the provider's app from ``manifest`` and connects it. Empty
        for a service with no ``manifest``."""
        if cls.manifest:
            return f"/api/apps/core/services/{cls.slug}/manifest"
        return ""

    @classmethod
    def get_callback_url(cls) -> str | None:
        """The address that the provider returns a sign-in or an install to. An admin
        registers it at the provider. None until ``urls.endpoint`` is set."""
        if endpoint := get_settings().urls.endpoint:
            return f"{endpoint.rstrip('/')}/api/oauth/callback"

    @classmethod
    def get_logo(cls) -> Path | None:
        module = sys.modules.get(cls.__module__)
        if module and (source := vars(module).get("__file__")):
            path = Path(source).with_name("logo.svg")
            if path.is_file():
                return path

    @classmethod
    async def get_install_url(cls) -> str:
        """The route that installs the service's app at the provider. Empty before the
        service's card holds the client, or when its ``Authentication`` offers no install."""
        row = await VaultSecret.lookup(db_session(), cls.secret_kind, Audience.service(cls.slug))
        return cls.Authentication.get_install_url(row)

    @classmethod
    async def get(cls) -> VaultSecret:
        """The service's vault row. ``ServiceDisabledError`` when druks.toml disables the
        service, ``ServiceNotConnectedError`` when nobody connected it."""
        if cls.slug not in service_registry:
            raise ServiceDisabledError(cls.slug)
        if row := await VaultSecret.lookup(
            db_session(), cls.secret_kind, Audience.service(cls.slug)
        ):
            return row
        raise ServiceNotConnectedError(cls.slug)

    @classmethod
    async def get_host(cls) -> str:
        """``host``, with the value of each field of the card that it names in braces.
        ``ServiceNotConnectedError`` when the host names a field and nobody connected the
        service."""
        if "{" not in cls.host:
            return cls.host
        return cls.host.format(**(await cls.get()).identity)

    @classmethod
    def is_enabled(cls) -> bool:
        """Whether druks.toml leaves this service in the installation. The registry
        hides a disabled service."""
        return get_settings().services.get(cls.slug, {}).get("enabled", True)

    @classmethod
    def is_configured(cls) -> bool:
        """Whether druks.toml holds a field of the card of this service. The card then
        refuses a change. A table that holds only ``enabled`` leaves the card to the
        Connections page."""
        return bool(get_settings().services.get(cls.slug, {}).keys() - {"enabled"})

    @classmethod
    def is_managed(cls) -> bool:
        """Whether the manager manages this service, as ``manager.services`` says."""
        return cls.slug in get_settings().manager.services

    @classmethod
    async def get_grant(cls) -> VaultSecret | None:
        """The installed app's grant: the OAuth connection the service itself holds."""
        return await VaultSecret.get_service_grant(db_session(), Audience.service(cls.slug))

    @classmethod
    async def get_access_token(cls) -> str:
        """The access token of the installed app's grant."""
        grant = await cls.get_grant()
        if not grant:
            raise ServiceNotConnectedError(cls.slug)
        return await Connection(cls, grant).get_access_token()

    @classmethod
    async def sync_configuration(cls, session: AsyncSession) -> None:
        """Store each service that druks.toml configures as its card."""
        configuration = get_settings()
        for slug, entry in configuration.services.items():
            if not entry.keys() - {"enabled"}:
                continue
            service = service_registry.get(slug)
            if not service:
                # A manager can write the table before the app release that reads it.
                logger.info(
                    "No installed app declares the service %r. Druks ignores [services.%s].",
                    slug,
                    slug,
                )
                continue
            model = service.settings_model
            if service.is_managed():
                # A key that ``Settings`` does not declare becomes a fact.
                fields = {
                    name: (field.annotation, field)
                    for name, field in model.model_fields.items()
                    if field_kind(field) != "secret" or name in entry
                }
                model = create_model(
                    model.__name__,
                    __config__=ConfigDict(extra="allow"),
                    **{"url": (str, ...), **fields},
                )
            try:
                settings = model.model_validate(entry)
            except ValidationError as error:
                invalid_fields = ", ".join(
                    f"services.{slug}.{item['loc'][0]}" for item in error.errors()
                )
                # The cause shows the values of the entry, and startup prints the traceback.
                raise ServiceConnectError(
                    f"The entry [services.{slug}] is not valid. Correct {invalid_fields}."
                ) from None
            row = await VaultSecret.lookup(session, service.secret_kind, Audience.service(slug))
            facts = row.identity if row else {}
            has_key_or_sign_in = service.Authentication.has_key_or_sign_in()
            if has_key_or_sign_in and facts.get("client_id") != entry.get("client_id"):
                # The entry changes the method, and the other method proved the facts.
                facts = {}
            await service._store(
                session,
                settings,
                proven_facts={name: value for name, value in facts.items() if name not in entry},
            )

    @classmethod
    async def _store(
        cls, session: AsyncSession, settings: BaseModel, proven_facts: dict
    ) -> VaultSecret:
        """Store the card. When a plain field of the card changes, such as the client ID or
        the organisation that the card names, every connection of the service ends first:
        the provider revokes a grant only for the client that made it, and a sign-in reaches
        only what the card named when the person signed in. A new secret keeps them."""
        secrets = {
            name: getattr(settings, name).get_secret_value()
            for name, field in type(settings).model_fields.items()
            if field_kind(field) == "secret" and getattr(settings, name)
        }
        identity = {
            name: value
            for name, value in settings.model_dump().items()
            if name not in secrets and value
        } | proven_facts
        if cls.Authentication.has_key_or_sign_in():
            has_key = "api_key" in secrets
            has_client = "client_id" in identity
            if has_key == has_client:
                raise ServiceConnectError(
                    f"Give {cls.title} an API key or a sign-in client. Choose one method."
                )
            if has_client and not cls.is_managed() and "client_secret" not in secrets:
                raise ServiceConnectError(f"Enter the client secret for {cls.title}.")
        audience = Audience.service(cls.slug)
        if cls.Authentication.get_client():
            previous_row = await VaultSecret.lookup(session, cls.secret_kind, audience)
            stored_identity = previous_row.identity if previous_row else {}
            # A field that the stored card lacks holds its default, so a release that adds a
            # field with a default keeps the connections.
            changed_fields = {
                name
                for name, field in cls.settings_model.model_fields.items()
                if field_kind(field) != "secret"
                and identity.get(name) != stored_identity.get(name, field.get_default() or None)
            }
            if changed_fields:
                reason = "client_replaced" if "client_id" in changed_fields else "card_changed"
                for connection in await VaultSecret.list_connections(session, audience):
                    await connection.revoke(reason)
            else:
                # The card keeps what an install proved, such as the workspace of the app.
                identity = stored_identity | identity
        return await VaultSecret.store(
            session,
            cls.secret_kind,
            audience,
            identity=identity,
            secrets=secrets,
        )

    @classmethod
    def with_scopes(cls, *scopes: str, is_allowed_by_person: bool = False) -> ScopedService:
        """Declare this app's use of the service and the scopes its
        calls need. With ``is_allowed_by_person``, each person chooses in Settings
        whether the app runs on a sign-in of theirs, as ``list_sign_in_apps`` says."""
        if cls.Authentication.has_sign_in():
            return ScopedService(cls, scopes, is_allowed_by_person=is_allowed_by_person)
        raise TypeError(f"{cls.__name__} offers no sign-in")

    @classmethod
    async def list_for_account(cls, account: Account) -> list[Connection]:
        """The account's live sign-ins, without declaring an app's scope requirements."""
        return [
            Connection(cls, row)
            for row in await VaultSecret.list_account_connections(
                db_session(), Audience.service(cls.slug), account.id
            )
        ]

    @classmethod
    def declarations(cls) -> "list[ScopedService]":
        return [
            value
            for owner in [*iter_apps(), *workflow_registry.all()]
            for value in vars(owner).values()
            if isinstance(value, ScopedService) and value.service is cls
        ]

    @classmethod
    def list_used_by(cls) -> set[str]:
        """The names of the apps and of the Workflow files that use the service: each one
        that declares scopes of it, each app with an instruction that takes a secret of it,
        and the app that defines it."""
        names = {declaration.owner.name for declaration in cls.declarations()}
        for app in app_registry.all():
            takes_secret = any(
                secret.service is cls
                for instruction in app.instructions.all()
                for secret in instruction.secrets
            )
            if takes_secret or cls.__module__.startswith(f"{app.package}."):
                names.add(app.name)
        return names

    @classmethod
    def list_sign_in_apps(cls) -> list[str]:
        """The names of the apps and of the Workflow files that a person lets run on a
        sign-in of theirs: each one that declares the service with
        ``is_allowed_by_person``, and each app that has a workflow that runs on a sign-in.
        The name of a Workflow file has a hyphen, and the name of an app has none."""
        return sorted(
            declaration.owner.name
            for declaration in cls.declarations()
            if declaration.is_allowed_by_person
            or any(workflow.subject is Connection for workflow in declaration.owner.workflows.all())
        )

    @classmethod
    def list_shared_apps(cls) -> list[str]:
        """The names of the apps of ``list_sign_in_apps`` that show the items of a sign-in
        to each person who can use the app."""
        return sorted(
            declaration.owner.name for declaration in cls.declarations() if declaration.is_shared
        )

    @classmethod
    def scopes(cls) -> tuple[str, ...]:
        """The union of every installed declaration's scopes — the consent ask."""
        scopes = {scope for declaration in cls.declarations() for scope in declaration.scopes}
        if client := cls.Authentication.get_client():
            scopes.update(client.identity_scopes)
        return tuple(sorted(scopes))

    @classmethod
    def get_profile(cls, identity: dict) -> dict:
        """The facts that name the person at the provider: login, email, name. Not the
        authority or the identity key, which only match the sign-in to its account."""
        client = cls.Authentication.get_client()
        hidden = ("authority", client.identity_key if client else "")
        return {key: value for key, value in identity.items() if key not in hidden}

    @classmethod
    async def prepare_sandbox(cls, host: "Host", connection: Connection) -> None:
        """Put on a sandbox what this service's credential needs there. Druks calls it
        before each chat turn for each sign-in that the sandbox holds. Before an agent
        call starts, it calls it for each row of the service that the workspace gives,
        then for each sign-in."""

    @classmethod
    async def get_oauth_client(cls) -> OauthClient:
        client = cls.Authentication.get_client()
        if not client:
            raise TypeError(f"{cls.__name__} declares no OAuth client")
        row = await cls.get()
        if not row.identity.get("client_id"):
            raise ServiceNotConnectedError(cls.slug, NO_SIGN_IN_CLIENT.format(title=cls.title))
        authorization_endpoint = client.authorization_endpoint.format(**row.identity)
        if cls.is_managed():
            manager = get_settings().manager
            return OauthClient(
                provider=cls.slug,
                authorization_endpoint=authorization_endpoint,
                token_endpoint=f"{row.identity['url'].rstrip('/')}/oauth/token",
                client_id=row.identity["client_id"],
                extra_authorize_params=client.extra_authorize_params,
                token_headers={"Authorization": f"Bearer {manager.token.get_secret_value()}"},
                state_prefix=f"{manager.audience}.",
                redirect_uri=f"{manager.issuer.rstrip('/')}/services/{cls.slug}/oauth/callback",
                is_grant_revoked=cls.Authentication.is_grant_revoked,
                supports_narrow_tokens=client.supports_narrow_tokens,
            )
        return OauthClient(
            provider=cls.slug,
            authorization_endpoint=authorization_endpoint,
            token_endpoint=client.token_endpoint.format(**row.identity),
            revocation_endpoint=client.revocation_endpoint.format(**row.identity),
            client_id=row.identity["client_id"],
            client_secret=row.secrets["client_secret"],
            basic_auth=client.basic_auth,
            extra_authorize_params=client.extra_authorize_params,
            is_grant_revoked=cls.Authentication.is_grant_revoked,
            post_token=cls.Authentication.post_token,
            supports_narrow_tokens=client.supports_narrow_tokens,
        )

    @classmethod
    async def install(cls, session: AsyncSession, tokens: dict) -> None:
        """Record what the install proves. With an ``oauth`` method, keep its grant as the
        service's own in place of the previous one, and drop a pasted key: a service holds
        one method at a time. The grant keeps the secrets that ``complete_install`` returns, or
        else the refresh token or the access token of ``tokens``."""
        secrets = await cls.Authentication.complete_install(tokens)
        row = await cls.get()
        row.updated_at = Base.utc_now()
        if cls.Authentication.oauth:
            audience = Audience.service(cls.slug)
            if previous_grant := await VaultSecret.get_service_grant(session, audience):
                await previous_grant.revoke("reinstalled")
            refresh_token = tokens.get("refresh_token", "")
            if not secrets and not refresh_token:
                secrets = {"access_token": tokens["access_token"]}
            await VaultSecret.connect(
                session,
                audience,
                account_id=None,
                refresh_token=refresh_token,
                scopes=tokens.get("scope", "").replace(",", " ").split(),
                secrets=secrets,
            )
            keys = {
                field_name
                for name, method in cls.Authentication.get_shared_methods()
                if name != "oauth"
                for field_name in method.fields
            }
            row.secrets = {name: value for name, value in row.secrets.items() if name not in keys}

        await clear_stop(cls.slug)

    @classmethod
    async def issue_token(
        cls, resources: tuple[str, ...] = (), *, name: str = "", access: str = ""
    ) -> tuple[str, datetime | None]:
        """The token a sandbox fetches under ``name``, and its expiry: a resource recipe's
        when ``resources`` names one, else what the service's ``Authentication`` gives."""
        if resources and resources[0].partition("/")[0] in cls.resources:
            # A resource's token covers that resource alone.
            [resource] = resources
            slug, _, key = resource.partition("/")
            return await cls.resources[slug](key).get_token()
        return await cls.Authentication.issue_token(resources, name=name, access=access)

    @classmethod
    async def is_set_up(cls) -> bool:
        """Whether the service's card is stored, from druks.toml or the Connections page. The
        service connects once the card holds what it acts with."""
        return bool(
            await VaultSecret.lookup(db_session(), cls.secret_kind, Audience.service(cls.slug))
        )

    @classmethod
    async def is_connected(cls) -> bool:
        """Whether the method that the service is connected with has what it needs: a pasted
        key's secrets on the row, or the installed app's grant. A service that only signs
        people in is connected by its row."""
        row = await VaultSecret.lookup(db_session(), cls.secret_kind, Audience.service(cls.slug))
        grant = await cls.get_grant() if row and cls.Authentication.oauth else None
        return cls.Authentication.is_connected(row, grant)

    @classmethod
    async def _get_connected_method(cls, session: AsyncSession) -> str | None:
        """The method that the stored card is connected with, as
        ``Authentication.get_connected_method`` says. None with no card."""
        row = await VaultSecret.lookup(session, cls.secret_kind, Audience.service(cls.slug))
        if row:
            grant = await cls.get_grant() if cls.Authentication.oauth else None
            return cls.Authentication.get_connected_method(row, grant)

    @classmethod
    async def has_sign_in(cls, session: AsyncSession) -> bool:
        """Whether people sign in to this service on this Druks. A card that takes a key or a
        sign-in client signs people in only while it holds the client."""
        if cls.Authentication.has_key_or_sign_in():
            return await cls._get_connected_method(session) == "sign_in"
        return cls.Authentication.has_sign_in()

    @classmethod
    async def has_login(cls, session: AsyncSession) -> bool:
        """Whether the service holds a login of its own: a pasted key, or the installed app's
        grant. An App's private key is no login."""
        if cls.Authentication.api_key or cls.Authentication.oauth:
            return await cls._get_connected_method(session) not in (None, "sign_in")
        return False

    @classmethod
    async def check_access(cls, row: VaultSecret) -> None:
        """Ask the provider whether the service can still act with the card ``row``. Raises
        ``ServiceStoppedError`` when the provider says that it cannot. Druks calls it once a
        day. The default asks ``verify`` about a pasted key, and stores nothing. A managed
        service has no key of its own to ask about."""
        has_verify = cls.verify.__func__ is not Service.verify.__func__
        has_key = (
            cls.Authentication.get_connected_method(row, None) in ("api_key", "jwt")
            or not cls.Authentication.get_methods()
        )
        if has_verify and has_key and not cls.is_managed():
            fields = cls.settings_model.model_fields
            settings = {name: value for name, value in row.identity.items() if name in fields}
            try:
                await cls.verify(cls.settings_model.model_validate(settings | dict(row.secrets)))
            except ServiceStoppedError as error:
                # A provider can quote the key in its answer, and the page shows this message.
                raise ServiceStoppedError(f"{cls.title} refused the key.") from error

    @classmethod
    async def connect(cls, payload: dict[str, str]) -> VaultSecret:
        """Verify and store a paste of the service's fields: secrets encrypted, the rest as
        identity facts. On a connected card a blank secret keeps the stored one, and so does a
        plain field that the paste leaves out. A blank plain field clears it. A pasted key
        ends the installed app's grant: a service holds one method at a time. On a card that
        takes a key or a sign-in client, a pasted key deletes the client, and a pasted client
        deletes the key. Another value of a plain field, such as the client ID, revokes every
        connection, as ``_store`` says."""
        if cls.is_configured():
            raise ServiceManagedError(cls.slug)
        fields = cls.settings_model.model_fields
        session = db_session()
        previous_row = await VaultSecret.lookup(
            session, cls.secret_kind, Audience.service(cls.slug)
        )
        pasted = {}
        if previous_row:
            pasted = {
                name: value for name, value in previous_row.identity.items() if name in fields
            } | dict(previous_row.secrets)
            client_id = payload.get("client_id", "").strip()
            if cls.Authentication.has_key_or_sign_in():
                if payload.get("api_key"):
                    pasted.pop("client_id", None)
                    pasted.pop("client_secret", None)
                if client_id:
                    pasted.pop("api_key", None)
            if client_id and client_id != pasted.get("client_id"):
                # The stored secret belongs to the client that the paste replaces.
                pasted.pop("client_secret", None)
        for name, value in payload.items():
            if name in fields:
                if field_kind(fields[name]) != "secret":
                    value = value.strip()
                    pasted.pop(name, None)
                if value:
                    pasted[name] = value
        labels = {spec["name"]: spec["label"] for spec in cls.connect_fields()}
        # A method is pasted whole or left out.
        for _, method in cls.Authentication.get_methods():
            names = list(method.fields)
            missing = [name for name in names if name not in pasted]
            if missing and len(missing) < len(names):
                raise ServiceConnectError(f"Enter {', '.join(labels[name] for name in missing)}.")
        try:
            settings = cls.settings_model.model_validate(pasted)
        except ValidationError as error:
            problems = get_redacted_problems(cls.settings_model, error)
            reasons = []
            if missing := [labels[name] for name in problems if name not in pasted]:
                reasons.append(f"Enter {', '.join(missing)}.")
            reasons += [
                f"{labels[name]}: {reason}" for name, reason in problems.items() if name in pasted
            ]
            raise ServiceConnectError(" ".join(reasons)) from error
        proven_facts = await cls.verify(settings)
        # The store ends the grants of another client first, so a key with a new client keeps
        # the reason client_replaced. A grant that is still live was made with this client.
        row = await cls._store(session, settings, proven_facts=proven_facts)
        has_pasted_key = any(
            payload.get(field_name)
            for name, method in cls.Authentication.get_shared_methods()
            if name != "oauth"
            for field_name in method.fields
        )
        if has_pasted_key and (
            grant := await VaultSecret.get_service_grant(session, Audience.service(cls.slug))
        ):
            await grant.revoke("key_pasted")
        await clear_refusal(cls.slug)
        await clear_stop(cls.slug)
        return row

    @classmethod
    async def disconnect(cls, session: AsyncSession) -> None:
        """Revoke the card, every account's sign-in, and the login its MCP servers derived.
        The provider keeps its application."""
        audience = Audience.service(cls.slug)
        for connection in await VaultSecret.list_connections(session, audience):
            await connection.revoke("service_disconnected")
        if row := await VaultSecret.lookup(session, cls.secret_kind, audience):
            await row.revoke("user")
        await clear_refusal(cls.slug)
        await clear_stop(cls.slug)
        await McpServer.remove_login(session, cls.mcp_host)
