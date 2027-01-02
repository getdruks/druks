import importlib
import pkgutil
from collections import UserDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType, ModuleType
from typing import TYPE_CHECKING, ClassVar

from druks.exceptions import AppsNotRegisteredError, RegistryUnavailableError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from druks.apps import App
    from druks.browser.sessions import BrowserSession
    from druks.chat.bots.base import Bot
    from druks.services import Service
    from druks.workflows import Instruction, Workflow

# Leaf-module names that carry self-registering capabilities. ``autodiscover``
# imports exactly these (``routes`` defines routers the loader mounts, ``pages``
# defines the app's screens; the rest fire registration as an import side
# effect). The set is the single source of truth for what "a capability module"
# is named.
_ROLES = frozenset(
    {
        "webhooks",
        "subscribers",
        "workflows",
        "tasks",
        "routes",
        "pages",
        "services",
        "channel",
        "hooks",
    }
)


_is_sealed = False


def seal() -> None:
    """Refuse each read of what the installation brings, from now on in this process. ``web``
    loads no installed app, so a read here would miss it with no error. ``web`` reads the
    catalog, and forwards to the worker what needs a class. A module of the Druks image can
    still declare an app, a workflow or a service, and use the class that it holds."""
    global _is_sealed
    _is_sealed = True


def is_sealed() -> bool:
    return _is_sealed


def _check_open(name: str) -> None:
    if _is_sealed:
        raise RegistryUnavailableError(name)


class Definitions:
    """What the files of one release declare, each by its name: the workflow of each Workflow
    file and of each watcher that polls, the instructions of the files that belong to no app,
    the event of each Watcher file, and the service of each Service file. This one declares
    nothing, which is all that ``web`` needs. ``druks.manifests.definitions`` makes the one
    of the worker."""

    # Why Druks cannot make what a file declares, by the name of that.
    failures: Mapping[str, Exception] = MappingProxyType({})
    workflows: "Mapping[str, type[Workflow]]" = MappingProxyType({})
    instructions: "Mapping[str, Instruction]" = MappingProxyType({})
    events: "Mapping[str, type[BaseModel]]" = MappingProxyType({})
    services: "Mapping[str, type[Service]]" = MappingProxyType({})

    def __init__(self, release_id: str | None = None) -> None:
        self.release_id = release_id

    def get_app_workflows(self, app: "type[App]") -> "Mapping[str, type[Workflow]]":
        """The workflows of the App file of ``app``, by kind."""
        return {}

    def takes(self, event: str) -> bool:
        """Whether a workflow or a record of the files takes the event ``event``."""
        return False


# The definitions of the release that this process runs. It is one variable, so a reader
# never sees a part of one release and a part of another.
_current = Definitions()
# The definitions that a request or a tick keeps to its end, when the process moves on.
_pinned: ContextVar[Definitions | None] = ContextVar("pinned_definitions", default=None)


def get_definitions() -> Definitions:
    """The definitions of the release that the caller works on: the one that ``pin`` holds
    for it, or else the one that this process runs."""
    return _pinned.get() or _current


def set_definitions(definitions: Definitions) -> None:
    """Make ``definitions`` what this process runs."""
    global _current
    _current = definitions


@contextmanager
def pin(definitions: Definitions) -> Iterator[None]:
    """Keep ``definitions`` for the block, also when this process moves to another release."""
    token = _pinned.set(definitions)
    try:
        yield
    finally:
        _pinned.reset(token)


def get_pinned() -> Definitions | None:
    return _pinned.get()


class Registry:
    """A named collection of self-registering capabilities, keyed by a string
    derived from each item. Re-registering the *same* item is idempotent (a
    re-imported module); a *different* item on an existing key is a collision and
    raises — two capabilities can't share a durable identity. ``all()`` returns
    the items in a stable order; ``get()`` resolves one by key."""

    def __init__(self, name: str, *, key: Callable[..., str]) -> None:
        self.name = name
        self._key = key
        self._items = {}

    @property
    def items(self) -> Mapping:
        """What the registry holds, by key."""
        return self._items

    def register(self, item):
        key = self._key(item)
        existing = self._items.get(key)
        if existing and existing is not item:
            raise ValueError(
                f"{self.name} registry already has key {key!r} — two capabilities "
                "can't share a durable identity; namespace or rename one"
            )
        self._items[key] = item
        return item

    def clear(self) -> None:
        self._items.clear()

    def get(self, key: str):
        return self.items.get(key)

    def all(self) -> list:
        items = self.items
        return [items[key] for key in sorted(items)]

    def __contains__(self, key: str) -> bool:
        return key in self.items

    def __len__(self) -> int:
        return len(self.items)


class ChosenByKey:
    """The base of classes of which a manifest file chooses one. ``key`` is what the file writes
    for it: a key such as ``call``, or the value of ``kind`` or ``type``. A direct subclass
    starts a family, and ``by_key`` holds its classes in the order of their definitions. No
    file chooses a class with no ``key``: it is a base, or the code names it."""

    by_key: ClassVar[dict[str, type]]

    def __init_subclass__(cls, *, key: str = "", **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if ChosenByKey in cls.__bases__:
            cls.by_key = {}
        if key and cls.by_key.setdefault(key, cls) is not cls:
            raise TypeError(
                f"{cls.__name__} and {cls.by_key[key].__name__} both have the key '{key}'."
            )


class InstalledRegistry(Registry):
    """What the installed apps, the services and the files bring. ``seal`` closes it."""

    @property
    def items(self) -> Mapping:
        _check_open(self.name)
        return super().items


class FileRegistry(InstalledRegistry):
    """A registry that also holds what the files of the release declare: ``name`` of its
    ``Definitions``. None of that registers, because another release has other definitions."""

    @property
    def items(self) -> Mapping:
        return {**super().items, **getattr(get_definitions(), self.name)}


class AppFileRegistry(Registry):
    """The workflows of an app that has an App file: each one that a module of its package
    registers, and those that the App file declares in the release."""

    def __init__(self, app: "type[App]") -> None:
        super().__init__("workflows", key=lambda workflow: workflow.kind)
        self._app = app

    @property
    def items(self) -> Mapping:
        return {**super().items, **get_definitions().get_app_workflows(self._app)}


class EventRegistry(UserDict):
    """The class of each event that a service or an app gives, by the name of the event.
    ``seal`` closes it."""

    def __init__(self) -> None:
        self._registered = {}

    @property
    def data(self) -> dict:
        _check_open("events")
        return self._registered

    def register(self, name: str, event: type["BaseModel"]) -> type["BaseModel"]:
        """File ``event`` under ``name`` when no event has the name. Returns the one that
        has it."""
        return self._registered.setdefault(name, event)


class ServiceRegistry(FileRegistry):
    """The services that druks.toml leaves in the installation: each one of Python, and the
    one of each Service file of the release. Druks reads druks.toml when a service is looked
    up, not when its class is defined, so importing a service needs no configuration."""

    def get(self, key: str):
        service = super().get(key)
        return service if service and service.is_enabled() else None

    def all(self) -> list:
        """The services that people and agents can set up. A service with no card field has
        nothing to set up, so no list of services shows it."""
        return [
            service
            for service in self.declared()
            if service.is_enabled() and service.settings_model.model_fields
        ]

    def declared(self) -> list:
        """Every service that Python or a file defines, enabled or not. It reads no
        configuration, so it answers where no installation is configured."""
        return super().all()

    def get_declared(self, slug: str) -> "type[Service] | None":
        """The service ``slug`` of ``declared``."""
        return super().get(slug)

    def list_sign_in_services(self) -> dict[str, type["Service"]]:
        """The declared services that people sign in to, by slug. A field of a manifest
        file that is typed with one holds a sign-in."""
        return {
            service.slug: service
            for service in self.declared()
            if service.Authentication.has_sign_in()
        }

    def list_granted_account_services(self) -> dict[str, type["Service"]]:
        """The declared services whose install grants Druks accounts at the provider, by
        slug. A field of a manifest file that is typed with one holds the ID of an account."""
        return {
            service.slug: service for service in self.declared() if service.has_granted_accounts()
        }

    def __contains__(self, key: str) -> bool:
        return bool(self.get(key))


def autodiscover(package: str, roles: frozenset[str] = _ROLES) -> list[ModuleType]:
    """Import every leaf module under ``package`` that one of ``roles`` names so the capability
    each one defines self-registers. Returns the imported modules so the loader
    can read routers off the ``routes`` ones; everything else works purely
    through the import side effect."""
    root = importlib.import_module(package)
    modules: list[ModuleType] = []
    for info in pkgutil.walk_packages(root.__path__, prefix=f"{package}."):
        if info.ispkg or info.name.split(".")[-1] not in roles:
            continue
        modules.append(importlib.import_module(info.name))
    return modules


# What the installation holds under a name of its own. Each class of Python registers when
# Python defines it, and needs no app.
service_registry = ServiceRegistry("services", key=lambda cls: cls.slug)
webhook_registry = InstalledRegistry(
    "webhooks", key=lambda cls: f"{cls.__module__}.{cls.__qualname__}"
)
# The ways people reach a Bot. A channel's name is the source of its conversations.
channel_registry = Registry("channels", key=lambda cls: cls.name)
# The workflow of each Workflow file and each Watcher file of the release, and the
# instructions of its files. No app owns them, and every account can use them.
workflow_registry = FileRegistry("workflows", key=lambda cls: cls.kind)
instruction_registry = FileRegistry("instructions", key=lambda instruction: instruction.id)

# Each ``WebhookEvent`` adds itself. ``get_event`` also finds the event of a Watcher file.
event_registry = EventRegistry()

app_registry = InstalledRegistry("apps", key=lambda app: app.name)


def iter_apps() -> "list[type[App]]":
    """Every app ``load_installed_apps`` registered when the process started."""
    if not app_registry:
        raise AppsNotRegisteredError
    return app_registry.all()


def get_app(name: str) -> "type[App]":
    for app in iter_apps():
        if app.name == name:
            return app
    raise KeyError(f"no installed app named {name!r}")


# Every App class that Python has defined, by its name. The loader registers the
# installed ones in app_registry.
_app_classes: "dict[str, type[App]]" = {}
# The App class that owns each Python package. A model, a workflow or a page finds
# its app from the module that defines it.
_app_packages: "dict[str, type[App]]" = {}


def register_app(app: "type[App]") -> None:
    """File the App class that Python just defined. Its name finds it, and its
    package belongs to it."""
    package = app.package
    if package:
        # Conflicting or overlapping claims are a packaging mistake — two installs
        # can't share a package.
        owner = _app_packages.get(package)
        if owner and owner.name != app.name:
            raise ValueError(
                f"package {package!r} already belongs to {owner.name!r} — "
                f"{app.name!r} can't claim it"
            )
        for registered, owner in _app_packages.items():
            nested = registered.startswith(f"{package}.") or package.startswith(f"{registered}.")
            if nested and owner.name != app.name:
                raise ValueError(
                    f"package {package!r} overlaps {registered!r} (owned by {owner.name!r}) — "
                    "package ownership must be unambiguous"
                )
        _app_packages[package] = app
    _app_classes[app.name] = app


def find_declaring_app(module: str) -> "type[App]":
    """The app whose package holds ``module``: its nearest claimed ancestor. Raises
    ``LookupError`` when no app's package contains the module. What ``module`` declares asks
    this for its own app, in ``web`` too. Code that runs what it finds asks
    ``get_app_by_module``."""
    prefix = module
    while prefix:
        if prefix in _app_packages:
            return _app_packages[prefix]
        prefix = prefix.rpartition(".")[0]
    raise LookupError(module)


def get_app_by_module(module: str) -> "type[App]":
    """The app that owns ``module``. Raises ``LookupError`` when no app's package contains
    the module."""
    _check_open("apps")
    return find_declaring_app(module)


def get_app_name(module: str) -> str:
    """The name of the app that owns ``module``. Raises ``LookupError`` when no
    app's package contains the module."""
    return get_app_by_module(module).name


class _SubjectApp:
    """``subject_app`` of a subject class and of each subject: the name of the app that
    defines the class, which is not always the app whose workflow runs on it. Raises
    ``WorkflowError`` for a class outside every app package."""

    def __get__(self, subject: object, subject_class: type) -> str:
        # The durable package imports this module.
        from druks.durable.exceptions import WorkflowError  # noqa: PLC0415

        # Each read looks the app up: a class can come before the App class of its package.
        try:
            return find_declaring_app(subject_class.__module__).name
        except LookupError:
            raise WorkflowError(
                f"{subject_class.__module__} declares subject {subject_class.__name__} outside "
                "every app package. Declare it in a module of the app's package, and "
                "import that module after the App class."
            ) from None


def _find(registry: str, name: str):
    _check_open(registry)
    # A durable name starts with the name of the app that declares it.
    if app := _app_classes.get(name.rpartition(".")[0]):
        return getattr(app, registry).get(name)


def _list(registry: str) -> list:
    _check_open(registry)
    # One order for the whole installation, whatever order the apps loaded in.
    items = {}
    for app in _app_classes.values():
        items.update(getattr(app, registry).items)
    return [items[name] for name in sorted(items)]


def get_workflow(kind: str) -> "type[Workflow] | None":
    """The workflow that runs as ``kind``, or None when no loaded app and no Workflow
    file declares it."""
    return _find("workflows", kind) or workflow_registry.get(kind)


def iter_workflows() -> "list[type[Workflow]]":
    workflows = [*_list("workflows"), *workflow_registry.all()]
    return sorted(workflows, key=lambda workflow: workflow.kind)


def get_event(name: str) -> "type[BaseModel] | None":
    """The class of the event ``name`` that a manifest file can listen to. The fields of the
    event of a Watcher file take any value."""
    return get_definitions().events.get(name) or event_registry.get(name)


def iter_events() -> "dict[str, type[BaseModel]]":
    """The class of each event, by its name."""
    return {**event_registry, **get_definitions().events}


def get_instruction(id: str) -> "Instruction | None":
    return _find("instructions", id) or instruction_registry.get(id)


def iter_instructions() -> "list[Instruction]":
    instructions = [*_list("instructions"), *instruction_registry.all()]
    return sorted(instructions, key=lambda instruction: instruction.id)


def get_bot(id: str) -> "Bot | None":
    _check_open("bots")
    app = _app_classes.get(id.rpartition(".")[0])
    if app and app.bot and app.bot.id == id:
        return app.bot


def iter_bots() -> "list[Bot]":
    _check_open("bots")
    bots = {app.bot.id: app.bot for app in _app_classes.values() if app.bot}
    return [bots[id] for id in sorted(bots)]


def iter_browser_sessions() -> "list[BrowserSession]":
    return _list("browser_sessions")
