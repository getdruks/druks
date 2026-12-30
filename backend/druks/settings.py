import json
import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import asyncssh
from jsonpointer import JsonPointer, JsonPointerException
from opentelemetry import trace
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    NestedSecretsSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)
from sqlalchemy import make_url
from sqlalchemy_encrypted_field import validate_keys

from druks.core.utils.time import validate_timezone
from druks.exceptions import SettingsNotConfiguredError, UnknownMachineError

DEFAULT_DATA_DIR = Path("/var/lib/druks")

# The empty MCP catalog Druks ships. Startup loads ``mcp_catalog_path``
# unconditionally, so the file stays even though it declares nothing.
PACKAGED_MCP_CATALOG = Path(__file__).with_name("mcp") / "catalog.json"

# The MCP servers the dashboard offers to add; ``mcp_directory_path`` points a
# deployment at its own file.
PACKAGED_MCP_DIRECTORY = Path(__file__).with_name("mcp") / "directory.json"


def _expand_path(value):
    if isinstance(value, str):
        return Path(value).expanduser()
    if isinstance(value, Path):
        return value.expanduser()
    return value


def _expand_optional_path(value):
    return _expand_path(value) if value else None


def _get_apps_database_url(values: dict) -> SecretStr:
    url = make_url(values["database_url"].get_secret_value()).set(database="druks_apps")
    return SecretStr(url.render_as_string(hide_password=False))


SecretsKey = Annotated[SecretStr, BeforeValidator(validate_keys)]
ExpandedPath = Annotated[Path, BeforeValidator(_expand_path)]
OptionalExpandedPath = Annotated[Path | None, BeforeValidator(_expand_optional_path)]


def find_config() -> Path | None:
    """The druks.toml of the install: the file that DRUKS_CONFIG names, or else
    ``druks.toml`` in the current folder. None when there is neither."""
    if configured := os.environ.get("DRUKS_CONFIG"):
        path = Path(configured).expanduser()
        if path.is_file():
            return path
        raise ValueError(f"DRUKS_CONFIG is not a file: {path}")
    default = Path("druks.toml")
    return default if default.is_file() else None


def _secrets_dir() -> Path | None:
    if configured := os.environ.get("DRUKS_SECRETS_DIR"):
        path = Path(configured).expanduser()
        if path.is_dir():
            return path
        raise ValueError(f"DRUKS_SECRETS_DIR is not a directory: {path}")


def secret_variable(key: str) -> str:
    """The environment variable of the secret ``key``: DRUKS_ and the key path, with
    ``_`` for each dot."""
    return f"DRUKS_{key.replace('.', '_').upper()}"


def _pick(values: dict, keys: tuple[str, ...]) -> dict:
    """The dotted ``keys`` that ``values`` sets, in the nested shape of ``values``."""
    picked: dict = {}
    for key in keys:
        table, _, name = key.rpartition(".")
        scope = values.get(table) if table else values
        if isinstance(scope, dict) and name in scope:
            target = picked.setdefault(table, {}) if table else picked
            target[name] = scope[name]
    return picked


class _TomlSource(TomlConfigSettingsSource):
    def __call__(self) -> dict:
        def drop_blank_values(value):
            if isinstance(value, dict):
                return {key: drop_blank_values(item) for key, item in value.items() if item != ""}
            return value

        document = drop_blank_values(super().__call__())
        for key in Settings.secret_keys():
            if _pick(document, (key,)):
                raise ValueError(
                    f"druks.toml: {key} is a secret. Set {secret_variable(key)} in the "
                    f"environment, or write the file {key} in DRUKS_SECRETS_DIR."
                )
        for name, field in Settings.model_fields.items():
            if field.alias and (name in document or field.alias in document):
                raise ValueError(
                    f"druks.toml: {name} is not a druks.toml key. "
                    f"Set {field.alias} in the environment."
                )
        if "managed_by" in document:
            raise ValueError("druks.toml: managed_by is now the [manager] table.")
        for name, table in document.get("apps", {}).items():
            if set(table) - {"enabled"}:
                raise ValueError(
                    f"druks.toml: [apps.{name}] holds a key other than enabled. Remove it."
                )
        for section in ("apps", "services"):
            for name, table in document.get(section, {}).items():
                if not isinstance(table.get("enabled", True), bool):
                    raise ValueError(f"druks.toml: {section}.{name}.enabled must be true or false.")
        for slug, table in document.get("services", {}).items():
            if not table.get("enabled", True) and set(table) - {"enabled"}:
                raise ValueError(
                    f"druks.toml: [services.{slug}] is disabled and holds a card field. Remove it."
                )
        for provider_id, table in document.get("providers", {}).items():
            if "api_key" in table:
                raise ValueError(
                    f"druks.toml: providers.{provider_id}.api_key is a secret. Write the file "
                    f"providers.{provider_id}.api_key in DRUKS_SECRETS_DIR."
                )
        return document


def _pick_injected(values: dict, variables: Mapping[str, str | None]) -> dict:
    """What the environment sets: the settings that carry an alias, and each secret
    under the name that ``secret_variable`` builds from its key. A secret in both
    places is refused, so neither one overrides."""
    aliases = {field.alias for field in Settings.model_fields.values() if field.alias}
    secrets: dict = {}
    secrets_dir = _secrets_dir()
    for key in Settings.secret_keys():
        # The sources hold each variable name in lowercase.
        variable = secret_variable(key).lower()
        if variable in variables:
            if secrets_dir and (secrets_dir / key).is_file():
                raise ValueError(
                    f"{key} is set in the environment and in a secret file. Remove one of them."
                )
            table, _, name = key.rpartition(".")
            target = secrets.setdefault(table, {}) if table else secrets
            target[name] = variables[variable]
    return {key: value for key, value in values.items() if key in aliases} | secrets


class _EnvSource(EnvSettingsSource):
    def __call__(self) -> dict:
        return _pick_injected(super().__call__(), self.env_vars)


class _DotEnvSource(DotEnvSettingsSource):
    def __call__(self) -> dict:
        return _pick_injected(super().__call__(), self.env_vars)


class _SecretsSource(NestedSecretsSettingsSource):
    def __call__(self) -> dict:
        # Each file in the table of a configured service is a secret of its card.
        tables = tuple(f"services.{slug}" for slug in self.current_state.get("services", {}))
        values = _pick(super().__call__(), (*Settings.secret_keys(), *tables, "providers"))
        # Each file apps.<name>.<field> is a secret setting of an app, and its value is
        # the text it holds: decoded as JSON, 12345 or a key file in JSON is no string.
        apps: dict[str, dict[str, str]] = {}
        for name, text in self.env_vars.items():
            if not name.startswith("apps."):
                continue
            table, _, field = name.removeprefix("apps.").partition(".")
            if field == "enabled":
                raise ValueError(
                    f"The secret file {name} switches the app {table!r}, which only "
                    f"druks.toml does. Remove the file, and set [apps.{table}] enabled."
                )
            apps.setdefault(table, {})[field] = text
        if apps:
            values["apps"] = apps
        # The merge keeps the order of this source, and the first provider of druks.toml sets
        # the shared defaults.
        providers = self.current_state.get("providers", {})
        values["providers"] = dict.fromkeys(providers, {}) | values.get("providers", {})
        return values


class Manager(BaseModel):
    """Who manages the services: it issues their tokens and signs the events it forwards."""

    name: str = ""
    jwks_url: str = ""
    issuer: str = ""
    audience: str = ""
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    identity_endpoint: str = ""
    # The services it manages. Each one's table gives the ``url`` where it answers.
    services: list[str] = []
    # The credential of the manager's token exchange: the secret file ``manager.token``.
    token: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _is_fully_configured(self) -> "Manager":
        endpoints = {
            "manager.authorization_endpoint": self.authorization_endpoint,
            "manager.token_endpoint": self.token_endpoint,
            "manager.identity_endpoint": self.identity_endpoint,
        }
        missing_endpoints = [name for name, value in endpoints.items() if not value.strip()]
        has_sign_in = len(missing_endpoints) < len(endpoints)
        if has_sign_in and missing_endpoints:
            raise ValueError(f"[manager] requires {', '.join(missing_endpoints)}")
        values = {
            "manager.name": self.name,
            "manager.jwks_url": self.jwks_url,
            "manager.issuer": self.issuer,
            "manager.audience": self.audience,
            "manager.services": ", ".join(self.services),
            "manager.token": self.token.get_secret_value(),
        }
        missing = [name for name, value in values.items() if not value.strip()]
        if missing and (has_sign_in or len(missing) < len(values)):
            raise ValueError(f"[manager] requires {', '.join(missing)}")
        return self


class Identity(BaseModel):
    # ``none``: no authentication. ``header``: the edge asserts an email in
    # ``identity.header``; ``jwt``: a signed JWT there. Bearer tokens resolve first.
    mode: Literal["none", "header", "jwt"] = "none"
    # No default: the operator names their edge's header explicitly — druks
    # blesses no provider.
    header: str = ""
    jwks_url: str = ""
    jwt_issuer: str = ""
    jwt_audience: str = ""
    jwt_identity_claim: str = "/email"

    @model_validator(mode="after")
    def _auth_mode_is_fully_configured(self) -> "Identity":
        if self.mode != "none" and not self.header.strip():
            raise ValueError(
                "identity.header must name the edge's identity header "
                f"when identity.mode={self.mode}"
            )
        if self.mode != "none" and self.header.strip().lower() == "authorization":
            # Authorization is the PAT slot and always parses bearer-first — an
            # assertion configured there could never be read, locking everyone out.
            raise ValueError("identity.header cannot be Authorization — that slot is PAT-only")
        if self.mode == "jwt":
            required = {
                "identity.jwks_url": self.jwks_url,
                "identity.jwt_issuer": self.jwt_issuer,
                "identity.jwt_audience": self.jwt_audience,
                "identity.jwt_identity_claim": self.jwt_identity_claim,
            }
            missing = [name for name, value in required.items() if not value.strip()]
            if missing:
                raise ValueError(f"identity.mode=jwt requires {', '.join(missing)}")
            try:
                JsonPointer(self.jwt_identity_claim)
            except JsonPointerException as error:
                raise ValueError(
                    "identity.jwt_identity_claim must be a JSON Pointer, such as /email"
                ) from error
        return self


class Urls(BaseModel):
    # The dashboard base URL. OAuth connect callbacks build on it; empty
    # disables connecting OAuth MCP servers, loudly.
    endpoint: str = ""
    # The public webhook hostname Caddy serves.
    webhook_host: str = ""
    # The URL of Druks' own ``/mcp`` that a box, the calls server, and Druks' schedule
    # calls dial, such as an address on a private network that the providers do not
    # reach. Empty: ``/mcp`` on ``webhook_base``, and ``PROXY_MCP_URL`` for a box that
    # sends through the secrets proxy.
    mcp_url: str = ""

    @model_validator(mode="after")
    def _mcp_url_is_an_absolute_url(self) -> "Urls":
        # Druks scopes the box's key to the host of this URL, so the URL needs a host.
        address = urlsplit(self.mcp_url)
        if self.mcp_url and (address.scheme not in ("http", "https") or not address.hostname):
            raise ValueError(
                "urls.mcp_url is not an absolute http or https URL with a host. "
                "Set a URL such as http://100.64.0.5/mcp, or leave it empty."
            )
        return self

    @property
    def webhook_base(self) -> str:
        """The base URL that providers reach: the webhook host, else the endpoint."""
        if self.webhook_host:
            return f"https://{self.webhook_host}"
        return self.endpoint.rstrip("/")


class Machine(BaseModel):
    """A provider and the size of a box on it: a ``cpu`` and a ``memory_gb``, or the
    ``instance_type`` of a provider that sizes by type. Druks sends them to Drukbox as they
    are. A machine with no size gets the provider's default size."""

    model_config = {"frozen": True, "extra": "forbid"}

    provider: str
    cpu: int | None = Field(default=None, ge=1)
    memory_gb: int | None = Field(default=None, ge=1)
    instance_type: str = ""
    # Its key in ``[sandbox.machines]``. Empty for a machine that names only a provider.
    name: str = ""

    @model_validator(mode="after")
    def _sizes_one_way(self) -> "Machine":
        if self.instance_type and (self.cpu or self.memory_gb):
            raise ValueError(
                "A machine with an instance_type takes no cpu or memory_gb, because the type "
                "gives the size. Remove them."
            )
        return self


class Sandbox(BaseModel):
    # The drukbox control plane. An empty service_url turns sandbox execution off.
    service_url: str = ""
    service_token: SecretStr = SecretStr("")
    # The provider of every box and template that no machine and no sandbox names. Empty →
    # drukbox decides.
    provider: str = ""
    # The machines that a box can run on, by name.
    machines: dict[str, Machine] = {}
    # The name of the default machine. Empty → a box that names no machine runs on
    # ``provider``, at the provider's default size.
    machine: str = ""
    # Empty → drukbox decides.
    image: str = ""
    # The issuer base URL the secrets exchange dials: the web process on the
    # host loopback, or the Caddy issuer listener for a drukbox on another server.
    issuer_url: str = "http://127.0.0.1:8001"
    # The secrets proxy that a box sends through. Empty: a box sends directly.
    proxy_url: str = ""
    # Sized for the slowest provisioner.
    timeout: float = 180.0

    @field_validator("machines")
    @classmethod
    def _names_machines_by_key(cls, machines: dict[str, Machine]) -> dict[str, Machine]:
        for name, machine in machines.items():
            if machine.name and machine.name != name:
                raise ValueError(
                    f"[sandbox.machines.{name}] has name = {machine.name!r}. A machine takes "
                    "its name from its key. Remove name."
                )
        return {
            name: machine.model_copy(update={"name": name}) for name, machine in machines.items()
        }

    @model_validator(mode="after")
    def _names_declared_machines(self) -> "Sandbox":
        if self.machine and self.machine not in self.machines:
            raise ValueError(
                f"[sandbox] machine is {self.machine!r}, and the machines are: "
                f"{', '.join(self.machines) or 'none'}. Name one of them."
            )
        return self

    @property
    def default_machine(self) -> Machine:
        """The machine of a box whose sandbox names none: the machine that ``machine``
        names, else ``provider`` at its default size."""
        return self.machines.get(self.machine, Machine(provider=self.provider))

    def get_machine(self, *, provider: str | None = None, machine: str = "") -> Machine:
        """The machine of a box whose sandbox names ``provider`` or ``machine``. A provider
        wins: the box runs there at the provider's default size. A ``machine`` names one of
        ``machines``, and an empty one gives the default machine. Raises
        ``UnknownMachineError`` for a name that no machine declares."""
        if provider:
            return Machine(provider=provider)
        if not machine:
            return self.default_machine
        if machine not in self.machines:
            raise UnknownMachineError(machine, list(self.machines))
        return self.machines[machine]


class Browser(BaseModel):
    # An HTTP proxy the browser leaves through instead of the box IP. It may
    # carry a user name and password. Empty means no proxy anywhere.
    proxy: SecretStr = SecretStr("")
    # ``login``: only the login window uses the proxy. ``all``: the login window
    # and every borrow use it.
    proxy_scope: Literal["login", "all"] = "login"
    # The IANA timezone of the proxied browser, in the proxy's region. Empty
    # keeps the container default.
    timezone: str = ""


class Anthropic(BaseModel):
    model_config = {"extra": "forbid"}

    # How a person signs in with a subscription: the OAuth login on the Connect page, or
    # a pasted ``claude setup-token``.
    sign_in: Literal["oauth", "setup_token"] = "oauth"


class DirectoryProvider(BaseModel):
    """A provider that druks.toml gives the installation."""

    model_config = {"extra": "forbid"}

    # The provider's own ID of the model, such as anthropic/claude-sonnet-5.6.
    model: str
    # The secret file providers.<id>.api_key.
    api_key: SecretStr = Field(min_length=1)


class Providers(BaseModel):
    """``anthropic`` holds how a person signs in with a subscription. Each other table
    configures a provider, under its Models.dev ID."""

    model_config = {"extra": "allow"}

    anthropic: Anthropic = Anthropic()
    __pydantic_extra__: dict[str, DirectoryProvider] = Field(init=False)

    @property
    def configured(self) -> dict[str, DirectoryProvider]:
        return self.model_extra


class Traces(BaseModel):
    # The OTLP endpoint that takes the traces, with its path:
    # https://collector.example.com/v1/traces. Empty sends no trace.
    endpoint: str = ""
    # The headers of each export, as name=value pairs separated by commas.
    headers: SecretStr = SecretStr("")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        populate_by_name=True,
        env_prefix="DRUKS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Frozen so accidental ``settings.field = ...`` raises rather than
        # silently mutating shared state.
        frozen=True,
        # A bad secret-bearing field must not echo its value in boot logs or
        # doctor output.
        hide_input_in_errors=True,
    )

    timezone: Annotated[str, AfterValidator(validate_timezone)] = "UTC"
    # The Connections page names the manager on each managed card.
    manager: Manager = Manager()
    identity: Identity = Identity()
    urls: Urls = Urls()
    sandbox: Sandbox = Sandbox()
    browser: Browser = Browser()
    providers: Providers = Providers()
    traces: Traces = Traces()
    # An [apps.<name>] table with enabled = false leaves that app out of this installation.
    # A file apps.<name>.<field> puts a secret setting of the app in its table as plain
    # text, so no output shows the field.
    apps: dict[str, dict] = Field(default={}, repr=False, exclude=True)
    # A [services.<slug>] table makes the card of that service managed, or leaves the
    # service out of this installation when enabled = false. Each table holds its
    # secrets as plain text, so no output shows the field.
    services: dict[str, dict] = Field(default={}, repr=False, exclude=True)

    # Encrypts stored secrets at rest. A missing or malformed key refuses boot;
    # `druks setup` generates one.
    secrets_key: SecretsKey

    # ``data_dir`` is the root for files, run artifacts, and logs (via computed
    # properties below).
    data_dir: ExpandedPath = Field(default=DEFAULT_DATA_DIR, alias="DRUKS_DATA_DIR")

    # Postgres connection URL. Every engine factory and Alembic read this.
    database_url: SecretStr = SecretStr("postgresql+psycopg://druks:druks@localhost:5432/druks")
    # The database of the app server, on the server of ``database_url``. Without a value it is
    # ``druks_apps`` there.
    apps_database_url: SecretStr = Field(default_factory=_get_apps_database_url)
    # The address of the host where a container reaches the Postgres of the installation. The
    # app server gets it in place of a loopback host.
    apps_database_host: str = Field(default="", alias="DRUKS_APPS_DATABASE_HOST")
    # SQLAlchemy reads a pool size of 0 as unbounded.
    database_pool_size: int = Field(default=20, gt=0, alias="DRUKS_DATABASE_POOL_SIZE")
    database_max_overflow: int = Field(default=30, ge=0, alias="DRUKS_DATABASE_MAX_OVERFLOW")
    dbos_pool_size: int = Field(default=20, gt=0, alias="DRUKS_DBOS_POOL_SIZE")

    # Signs each message between core and the app server. ``druks apps serve`` needs it.
    app_server_secret: SecretStr = SecretStr("")
    # The image of the app server: the Druks image of this release. With a value, the apps
    # that do not ship with Druks run in an app server of Drukbox, and change with no restart.
    # Without one they run in web, and web cannot install them.
    app_server_image: str = Field(default="", alias="DRUKS_APP_SERVER_IMAGE")

    # A secret, because the URL can carry the Redis password.
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    # Per-VM SSH keys when drukbox returns them; empty otherwise.
    sandbox_keys_dir: ExpandedPath = Field(
        default=DEFAULT_DATA_DIR / "sandbox-keys",
        alias="DRUKS_SANDBOX_KEYS_DIR",
    )
    # Each harness owns one directory under this root. Druks copies only the
    # files that harness declares. Provider credentials come from the database.
    harness_config_root: ExpandedPath = Field(
        default=Path("~/.config/druks/harnesses"),
        alias="DRUKS_HARNESS_CONFIG_ROOT",
    )
    # Shared skills pushed into every VM. Real directories only: the push
    # follows symlinks and drops a target outside the mount.
    sandbox_skills_dir: OptionalExpandedPath = Field(  # type: ignore[assignment]
        default=None,
        alias="DRUKS_SKILLS_DIR",
    )
    # The MCP default-server catalog loaded at startup. No secrets in the file
    # (see druks/mcp/catalog.py).
    mcp_catalog_path: ExpandedPath = Field(
        default=PACKAGED_MCP_CATALOG,
        alias="DRUKS_MCP_CATALOG",
    )
    # The MCP servers the dashboard offers to add; a deployment can point this
    # at its own curated file.
    mcp_directory_path: ExpandedPath = Field(
        default=PACKAGED_MCP_DIRECTORY,
        alias="DRUKS_MCP_DIRECTORY",
    )

    log_level: str = Field(default="INFO", alias="DRUKS_LOG_LEVEL")
    # ``text`` writes each record as a line of text, ``json`` as one JSON object.
    log_format: Literal["text", "json"] = "text"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Each setting has one source. druks.toml sets ``timezone``, ``log_format``, and
        the tables. The environment sets the settings that carry an alias. A secret comes
        from the environment, or from its file when DRUKS_SECRETS_DIR names a directory."""
        return (
            init_settings,
            _TomlSource(settings_cls, toml_file=find_config()),
            _EnvSource(settings_cls),
            _DotEnvSource(settings_cls),
            _SecretsSource(
                file_secret_settings,
                secrets_dir=_secrets_dir(),
                secrets_nested_delimiter=".",
                secrets_prefix="",
            ),
        )

    @classmethod
    def secret_keys(cls) -> tuple[str, ...]:
        """The dotted key of each secret: its file name in DRUKS_SECRETS_DIR."""
        keys: list[str] = []
        for name, field in cls.model_fields.items():
            if field.annotation is SecretStr:
                keys.append(name)
            elif isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel):
                keys.extend(
                    f"{name}.{key}"
                    for key, table_field in field.annotation.model_fields.items()
                    if table_field.annotation is SecretStr
                )
        return tuple(keys)

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def manifests_dir(self) -> Path:
        return self.data_dir / "manifests"

    @property
    def skills_dir(self) -> Path:
        # Operator-installed skills, pushed into every VM. ``DRUKS_SKILLS_DIR``
        # overrides the writable default under ``data_dir``.
        return self.sandbox_skills_dir or (self.data_dir / "skills")


def load_settings(**values: str) -> Settings:
    """The settings of the installation. ``values`` win over each source."""
    return Settings(**values)  # pyright: ignore[reportCallIssue, reportArgumentType]


def list_disabled_apps() -> set[str]:
    """The apps that druks.toml turns off with ``enabled = false``. It also answers where no
    installation is configured."""
    if _settings:
        tables = _settings.apps
    else:
        tables = _TomlSource(Settings, toml_file=find_config())().get("apps", {})
    return {name for name, table in tables.items() if not table.get("enabled", True)}


def list_enabled_services() -> set[str]:
    """The services that druks.toml names and leaves on. It reads only druks.toml, so
    it answers where no installation is configured."""
    tables = _TomlSource(Settings, toml_file=find_config())().get("services", {})
    return {slug for slug, table in tables.items() if table.get("enabled", True)}


def list_disabled_services() -> set[str]:
    """The services that the installation turns off, even when an app imports them."""
    if _settings:
        tables = _settings.services
    else:
        tables = _TomlSource(Settings, toml_file=find_config())().get("services", {})
    return {slug for slug, table in tables.items() if not table.get("enabled", True)}


_settings: Settings | None = None


def configure_settings(settings: Settings) -> None:
    global _settings
    _settings = settings


def get_settings() -> Settings:
    if not _settings:
        raise SettingsNotConfiguredError
    return _settings


class _JsonFormatter(logging.Formatter):
    """One JSON object per record. Inside a span that Druks sends, the record names
    the span's trace."""

    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "exception": self.formatException(record.exc_info) if record.exc_info else None,
        }
        context = trace.get_current_span().get_span_context()
        # The span of a repeated read is valid too, but it is not sampled: only its end
        # tells whether it reaches the collector.
        if context.trace_flags.sampled:
            line["trace_id"] = trace.format_trace_id(context.trace_id)
            line["span_id"] = trace.format_span_id(context.span_id)
        return json.dumps(line)


def setup_logging(settings: Settings) -> None:
    if settings.log_format == "text":
        logging.basicConfig(
            level=settings.log_level,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(_JsonFormatter())
        logging.basicConfig(level=settings.log_level, handlers=[handler])
        # DBOS, FastMCP and uvicorn give their loggers handlers of text and stop
        # propagation. DBOS adds its handler only to a logger without one, and
        # setup_logging runs before DBOS starts.
        for name in ("dbos", "fastmcp", "uvicorn", "uvicorn.access"):
            logger = logging.getLogger(name)
            logger.handlers = [handler]
            logger.propagate = False
    # asyncssh logs every channel and sftp event at INFO, dozens per sandbox
    # operation. Real failures stay audible at WARNING.
    asyncssh.set_log_level(logging.WARNING)
    asyncssh.set_sftp_log_level(logging.WARNING)
    # httpx logs one line per request at INFO. The CLI polls drukbox every few
    # seconds, so those lines bury its own output.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def ensure_data_dirs(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    settings.skills_dir.mkdir(parents=True, exist_ok=True)
    settings.manifests_dir.mkdir(parents=True, exist_ok=True)
