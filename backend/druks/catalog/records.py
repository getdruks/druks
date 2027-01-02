"""The fourteen kinds of record of the catalog. A record says what an installed app, a
workflow, a service and so on is, so that a reader needs no class of it. Code that runs the
class reads the registry."""

from typing import TYPE_CHECKING, Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    TypeAdapter,
)
from pydantic import field_serializer as serializer
from sqlalchemy import (
    ColumnClause,
    ColumnElement,
    FromClause,
    TableClause,
    Text,
    cast,
    column,
    exists,
    func,
    select,
    table,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession

from druks.chat.enums import BotAccess
from druks.manifests import spec
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.ui.page import Route

if TYPE_CHECKING:
    from druks.accounts.models import Account
    from druks.secrets.models import VaultSecret
    from druks.user_settings.models import SettingsOverride

    from .reader import Catalog


# Reads the id of a run or an event as its key column holds it. Postgres has no integer
# outside these limits.
ID_TYPES = {
    "integer": TypeAdapter(Annotated[int, Field(ge=-(2**63), lt=2**63)]),
    "uuid": TypeAdapter(UUID),
}


class Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Record(Part):
    # The word for the kind of the record in ``catalog_records.kind``.
    record_kind: ClassVar[str]

    @property
    def key(self) -> str:
        """What names the record among the records of its kind."""
        raise NotImplementedError


class ManifestRecord(Record):
    """A record that holds the manifest of its file, if a file declares it."""

    @serializer("manifest", mode="wrap", check_fields=False)
    def dump_manifest(
        self, manifest: spec.Part | None, handler: SerializerFunctionWrapHandler
    ) -> JsonValue:
        # What the file leaves out has its default, also in the record.
        return manifest and manifest.model_dump(mode="json", by_alias=True, exclude_unset=True)


class SettingsField(Part):
    """One field that an operator sets, without its value."""

    name: str
    label: str
    help: str
    type: str
    # None for a secret.
    default: JsonValue
    choices: tuple[str, ...] | None
    choice_details: dict[str, dict[str, str]]
    section: str
    visible_when_field: str
    visible_when_values: tuple[JsonValue, ...]
    multiline: bool
    has_live_choices: bool

    @property
    def is_secret(self) -> bool:
        return self.type == "secret"


class ScopedService(Part):
    """The use of a service that an app or a Workflow file declares."""

    name: str
    service: str
    scopes: tuple[str, ...]
    is_allowed_by_person: bool
    is_shared: bool


class AppRecord(ManifestRecord):
    record_kind: ClassVar[str] = "app"

    name: str
    title: str
    icon: str
    description: str
    builtin: bool
    has_app_file: bool
    has_frontend: bool
    # The names of the pages that are the tabs of the app, in order.
    navigation: tuple[str, ...]
    guest_operations: tuple[str, ...]
    settings: tuple[SettingsField, ...]
    services: tuple[ScopedService, ...]
    # The slug of each service that the app uses, also with no scopes: with an instruction
    # that takes a secret of it, or because the app defines it.
    used_services: tuple[str, ...]
    manifest: spec.App | None
    # The table of each record of the App file, by the name of the record.
    tables: dict[str, str]

    @property
    def key(self) -> str:
        return self.name


class WorkflowRecord(ManifestRecord):
    record_kind: ClassVar[str] = "workflow"

    kind: str
    # None for a Workflow file and a Watcher file.
    app: str | None
    label: str
    description: str
    # The app that defines the subject, which is not always the app of the workflow.
    subject_app: str | None
    subject_type: str | None
    subject_label: str | None
    is_manifest: bool
    is_watcher: bool
    # The declared cron. An operator can set another one.
    every: str | None
    has_dispatch: bool
    settings: tuple[SettingsField, ...]
    services: tuple[ScopedService, ...]
    manifest: spec.Workflow | spec.AppWorkflow | None
    # The parts that give a type and a label to the values of a run. Empty for Python.
    givers: tuple[spec.Entry, ...]
    text_answers: tuple[str, ...]
    # The fingerprint of the file and of each Step file that it uses.
    digest: str

    @serializer("givers")
    def dump_givers(self, givers: tuple[spec.Entry, ...]) -> list[JsonValue]:
        return [
            giver.model_dump(mode="json", by_alias=True, exclude_unset=True) for giver in givers
        ]

    @property
    def key(self) -> str:
        return self.kind

    # The effective schedule. Druks resolves it as it resolves the model, the effort and
    # the timeout of an agent: the operator's override, or else the declared default. The
    # reconciler and the settings read both use these methods.
    async def get_schedule(
        self, session: AsyncSession, *, overrides: "dict[str, SettingsOverride] | None" = None
    ) -> str | None:
        from druks.user_settings.models import SettingsOverride  # noqa: PLC0415

        return await SettingsOverride.workflow_setting(
            session, kind=self.kind, field="schedule", default=self.every, overrides=overrides
        )

    async def has_enabled_schedule(
        self, session: AsyncSession, *, overrides: "dict[str, SettingsOverride] | None" = None
    ) -> bool:
        from druks.user_settings.models import SettingsOverride  # noqa: PLC0415

        if self.every:
            return await SettingsOverride.workflow_setting(
                session,
                kind=self.kind,
                field="schedule_enabled",
                default=True,
                overrides=overrides,
            )
        return False


class Owner(Part):
    """Which account owns a subject. ``shared``: none. ``column``: the account in ``column``.
    ``sign_in``: the account of the sign-in in ``column``, or of the sign-in that the subject
    is, which has no table."""

    rule: Literal["shared", "column", "sign_in"]
    column: str | None = None


class SubjectRecord(Record):
    record_kind: ClassVar[str] = "subject"

    app: str
    subject_type: str
    # None for a subject that is no row.
    table: str | None
    id_column: str = "id"
    # ``text`` for a column of each other type, whose text a run and an event hold.
    id_type: Literal["integer", "uuid", "text"] = "integer"
    owner: Owner
    # False for a record of an App file with no page, so no run is about a row of it.
    has_page: bool

    @property
    def key(self) -> str:
        return f"{self.app}.{self.subject_type}"

    @property
    def has_owner(self) -> bool:
        return self.owner.rule != "shared"

    def get_table(self, *columns: ColumnClause) -> TableClause:
        """The table of the subject with ``columns``, for a query. It has the id and the
        column of the owner too."""
        own = [column(name) for name in (self.id_column, self.owner.column) if name]
        return table(self.table, *{each.name: each for each in (*own, *columns)}.values())

    def get_id(self, row: FromClause) -> ColumnElement[str]:
        """The id of ``row``, a row of ``get_table``, as a run and an event hold it."""
        return cast(row.c[self.id_column], Text)

    def is_visible_to(self, row: FromClause, account: "Account | None") -> ColumnElement[bool]:
        """Whether ``account`` sees ``row``, a row of ``get_table``, as
        ``StoredSubject.is_visible_to`` says."""
        from druks.secrets.models import VaultSecret  # noqa: PLC0415

        account_id = account and account.id
        if self.owner.rule == "column":
            return row.c[self.owner.column] == account_id
        if self.owner.rule == "sign_in":
            sign_in = select(VaultSecret.account_id).where(
                VaultSecret.id == row.c[self.owner.column]
            )
            return sign_in.scalar_subquery() == account_id
        return true()

    def is_owned_by(
        self, subject_id: ColumnElement[str], account: "Account | None"
    ) -> ColumnElement[bool]:
        """Whether ``subject_id`` names a subject that belongs to ``account``."""
        from druks.secrets.models import VaultSecret  # noqa: PLC0415

        if self.table:
            row = self.get_table()
            ids = select(self.get_id(row)).where(self.is_visible_to(row, account))
            return subject_id.in_(ids)
        # The subject is a sign-in or an item of one, ``<id of the vault row>/<key>``.
        owned = select(VaultSecret.id).where(VaultSecret.account_id == (account and account.id))
        return func.split_part(subject_id, "/", 1).in_(owned)

    async def has_row(self, session: AsyncSession, subject_id: str, catalog: "Catalog") -> bool:
        """Whether the subject ``subject_id`` is still there. A subject that is identity
        alone always is. An id that the key column cannot hold names no row."""
        from druks.secrets.models import VaultSecret  # noqa: PLC0415

        if self.table:
            row = self.get_table()
            is_row = self.get_id(row) == subject_id
            if self.id_type in ID_TYPES:
                # The key column without a cast, so that Postgres uses its index.
                try:
                    row_id = ID_TYPES[self.id_type].validate_python(subject_id)
                except ValueError:
                    return False
                is_row = row.c[self.id_column] == row_id
            return await session.scalar(select(exists().where(is_row)))
        if self.owner.rule == "sign_in":
            row = await session.get(VaultSecret, subject_id.partition("/")[0])
            is_sign_in = row and row.kind == SecretKind.OAUTH and row.account_id
            return bool(is_sign_in and catalog.get_service(row.audience_name))
        return True


class PageRecord(Record, Route):
    record_kind: ClassVar[str] = "page"

    app: str
    name: str
    label: str
    route: str
    # The name of the page that the page hangs under.
    parent: str | None
    # The place of the page among the pages of its app, as the app declared them.
    order: int
    subject_type: str | None

    @property
    def key(self) -> str:
        return f"{self.app}.{self.name}"


class OperationRecord(Record):
    record_kind: ClassVar[str] = "operation"

    app: str
    id: str
    method: str
    path: str

    @property
    def key(self) -> str:
        return f"{self.app}.{self.id}"


class ToolRecord(Record):
    record_kind: ClassVar[str] = "tool"

    name: str
    # Empty for a tool of Druks.
    app: str
    # The JSON schema of the arguments.
    parameters: dict[str, JsonValue]
    # What a person types after ``!`` in a chat to call the tool.
    command: str | None

    @property
    def key(self) -> str:
        return self.name


class InstructionRecord(Record):
    record_kind: ClassVar[str] = "instruction"

    id: str
    # None for an instruction of a Workflow file or a Step file.
    app: str | None
    name: str | None
    description: str
    timeout: int | None

    @property
    def key(self) -> str:
        return self.id


class BotRecord(Record):
    record_kind: ClassVar[str] = "bot"

    id: str
    app: str
    access: BotAccess
    name: str | None
    description: str
    timeout: int | None
    user_tools: tuple[str, ...]
    admin_tools: tuple[str, ...]

    @property
    def key(self) -> str:
        return self.id


class AuthMethod(Part):
    """One method that a service authenticates with. ``fields`` are the fields of the card
    that an admin pastes for it."""

    fields: tuple[str, ...]


class AuthClient(AuthMethod):
    # The names that a manifest file writes in ``access``.
    access: tuple[str, ...]
    # The fact that tells the accounts at the provider apart. Empty when nobody signs in.
    identity_key: str


class ServiceAuth(Part):
    """How a service authenticates: each method that it has, by its name."""

    api_key: AuthMethod | None = None
    jwt: AuthMethod | None = None
    oauth: AuthClient | None = None
    sign_in: AuthClient | None = None
    # Whether an admin approves the app of the service at the provider.
    has_install: bool

    @property
    def client(self) -> AuthClient | None:
        return self.oauth or self.sign_in

    @property
    def has_sign_in(self) -> bool:
        """Whether people sign in through the client of the service: it names the identity
        fact that tells them apart."""
        return bool(self.client and self.client.identity_key)

    @property
    def has_key_or_sign_in(self) -> bool:
        """Whether the card takes either an API key or a sign-in client."""
        return bool(self.api_key and self.sign_in)

    def get_profile(self, identity: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """The facts of ``identity`` that name the person at the provider: login, email,
        name. Not the authority or the identity key, which only match the sign-in to its
        account."""
        hidden = ("authority", self.client.identity_key if self.client else "")
        return {key: value for key, value in identity.items() if key not in hidden}

    def get_login(self, identity: dict[str, JsonValue]) -> str:
        """How a person names the sign-in with ``identity``: its login at the provider, or
        else its email. Empty when the provider gives neither."""
        profile = self.get_profile(identity)
        return profile.get("login") or profile.get("email") or ""

    def get_connected_method(self, row: "VaultSecret", grant: "VaultSecret | None") -> str | None:
        """The name of the method that the card ``row`` is connected with now: a pasted method
        whose secrets are on the card, or ``oauth`` with a live ``grant``. A card that takes a
        key or a sign-in client is connected with ``sign_in`` while it holds the client."""
        if self.has_key_or_sign_in and row.identity.get("client_id"):
            return "sign_in"
        for name, method in (("api_key", self.api_key), ("jwt", self.jwt)):
            if method and all(field_name in row.secrets for field_name in method.fields):
                return name
        if self.oauth and grant and grant.is_live:
            return "oauth"

    def is_connected(self, row: "VaultSecret | None", grant: "VaultSecret | None") -> bool:
        """Whether the card ``row`` holds what the service acts with. A service that only
        signs people in is connected by its card."""
        has_shared_method = self.api_key or self.jwt or self.oauth
        return bool(row) and (not has_shared_method or bool(self.get_connected_method(row, grant)))


class ServiceRecord(Record):
    record_kind: ClassVar[str] = "service"

    slug: str
    title: str
    description: str
    docs: str
    # The host that a sandbox sends the secrets of the service to.
    host: str
    mcp_host: str
    # Whether druks.toml leaves the service in the installation.
    is_enabled: bool
    # Whether the service has something to set up.
    has_card_fields: bool
    auth: ServiceAuth
    has_granted_accounts: bool
    secret_kind: SecretKind

    @property
    def key(self) -> str:
        return self.slug

    async def get_card(self, session: AsyncSession) -> "VaultSecret | None":
        from druks.secrets.models import VaultSecret  # noqa: PLC0415

        return await VaultSecret.lookup(session, self.secret_kind, Audience.service(self.slug))

    async def get_grant(self, session: AsyncSession) -> "VaultSecret | None":
        """The grant of the installed app, for a service that has one."""
        from druks.secrets.models import VaultSecret  # noqa: PLC0415

        if self.auth.oauth:
            return await VaultSecret.get_service_grant(session, Audience.service(self.slug))

    async def is_set_up(self, session: AsyncSession) -> bool:
        """Whether the service's card is stored, from druks.toml or the Connections page."""
        return bool(await self.get_card(session))

    async def is_connected(self, session: AsyncSession) -> bool:
        """Whether the method that the service is connected with has what it needs: a pasted
        key's secrets on the row, or the installed app's grant. A service that only signs
        people in is connected by its row."""
        row = await self.get_card(session)
        grant = await self.get_grant(session) if row else None
        return self.auth.is_connected(row, grant)

    async def get_connected_method(self, session: AsyncSession) -> str | None:
        """The method that the stored card is connected with. None with no card."""
        if row := await self.get_card(session):
            return self.auth.get_connected_method(row, await self.get_grant(session))

    async def has_sign_in(self, session: AsyncSession) -> bool:
        """Whether people sign in to this service on this Druks. A card that takes a key or a
        sign-in client signs people in only while it holds the client."""
        if self.auth.has_key_or_sign_in:
            return await self.get_connected_method(session) == "sign_in"
        return self.auth.has_sign_in

    async def has_login(self, session: AsyncSession) -> bool:
        """Whether the service holds a login of its own: a pasted key, or the installed app's
        grant. An App's private key is no login."""
        if self.auth.api_key or self.auth.oauth:
            return await self.get_connected_method(session) not in (None, "sign_in")
        return False


class EventInput(Part):
    """A value of an event that an input of a Workflow file can take."""

    name: str
    type: str | None
    many: bool
    optional: bool


class EventRecord(Record):
    record_kind: ClassVar[str] = "event"

    name: str
    label: str | None
    # The slug of the service whose package defines the event, or that the watcher polls.
    # None for an event that several services publish.
    service: str | None
    inputs: tuple[EventInput, ...]
    source: Literal["webhook", "watcher"]
    # The place of the event among those of its module, as the author wrote them.
    order: int

    @property
    def key(self) -> str:
        return self.name


class Listener(Part):
    kind: Literal["App", "Workflow"]
    name: str
    # What in the App file takes the event: a workflow or a record. None for Python.
    label: str | None


class SubscriptionRecord(Record):
    record_kind: ClassVar[str] = "subscription"

    event: str
    listener: Listener

    @property
    def python_app(self) -> str | None:
        """The app whose Python takes the event. None when a manifest file does."""
        listener = self.listener
        return listener.name if listener.kind == "App" and not listener.label else None

    @property
    def key(self) -> str:
        listener = self.listener
        names = filter(None, (listener.kind, listener.name, listener.label))
        return f"{self.event}|{':'.join(names)}"


class WatcherRecord(ManifestRecord):
    """A watcher that polls. A watcher whose event nothing takes has only its event record."""

    record_kind: ClassVar[str] = "watcher"

    name: str
    # The kind of the workflow that polls.
    kind: str
    service: str
    emits: str
    every: str
    manifest: spec.Watcher

    @property
    def key(self) -> str:
        return self.name


class TaskRecord(Record):
    record_kind: ClassVar[str] = "task"

    # ``<app>.<function>``.
    name: str
    every: str
    app: str

    @property
    def key(self) -> str:
        return self.name


class BrowserSessionRecord(Record):
    record_kind: ClassVar[str] = "browser_session"

    app: str
    # ``<app>.<attribute>``, which names the session in the installation.
    name: str
    site: str | None

    @property
    def key(self) -> str:
        return self.name


# The class of each kind of record.
RECORDS: dict[str, type[Record]] = {
    record.record_kind: record
    for record in (
        AppRecord,
        WorkflowRecord,
        SubjectRecord,
        PageRecord,
        OperationRecord,
        ToolRecord,
        InstructionRecord,
        BotRecord,
        ServiceRecord,
        EventRecord,
        SubscriptionRecord,
        WatcherRecord,
        TaskRecord,
        BrowserSessionRecord,
    )
}
