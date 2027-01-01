"""Resolve an installed app from its ``druks.apps`` entry point."""

import importlib
from importlib.metadata import entry_points

from . import exceptions
from .base import App


def resolve_app(name: str) -> type[App]:
    """The single installed app named ``name``, loaded to its ``App`` class. Entry points
    are listed, not imported, so an unknown name fails before any app code runs. A
    packaging mistake is ``MalformedApp``, and app code that fails on import is
    ``AppImportError``."""
    matches = [entry for entry in entry_points(group="druks.apps") if entry.name == name]
    if not matches:
        raise exceptions.AppNotFound(f"no installed app named {name!r} — install its package first")
    if len(matches) > 1:
        # Two installed distributions register the same entry-point key — the name
        # keys the /api, settings, and migration namespaces, so this is a broken
        # install. Caught from metadata alone, without importing anything.
        raise exceptions.MalformedApp(
            f"app {name!r} is declared by {len(matches)} installed packages "
            f"({', '.join(entry.value for entry in matches)}) — uninstall all but one"
        )
    entry = matches[0]
    try:
        app = importlib.import_module(entry.module)
    except ModuleNotFoundError as error:
        if error.name == entry.module or entry.module.startswith(f"{error.name}."):
            raise exceptions.MalformedApp(
                f"entry point {entry.value!r} points at a module that isn't installed: {error}"
            ) from error
        # A dependency the entry module imports is missing — its code ran and failed.
        raise exceptions.AppImportError(
            f"app entry module {entry.module!r} failed to import: {error}"
        ) from error
    except Exception as error:
        raise exceptions.AppImportError(
            f"app entry module {entry.module!r} failed to import: {error}"
        ) from error
    for attribute in filter(None, (entry.attr or "").split(".")):
        try:
            app = getattr(app, attribute)
        except AttributeError as error:
            raise exceptions.MalformedApp(
                f"entry point {entry.value!r} names {attribute!r}, which its module doesn't define"
            ) from error
    # ast-grep-ignore: isinstance-guards -- An entry point can name any object.
    if not (isinstance(app, type) and issubclass(app, App)):
        raise exceptions.MalformedApp(f"entry point {entry.value!r} is not an App")
    # The entry-point key must equal the class's ``name`` — the key scopes the /api,
    # settings, and migration namespaces, which is what lets the duplicate-key check
    # above stand in for a duplicate-name check without importing sibling apps.
    if app.name != name:
        raise exceptions.MalformedApp(
            f"app {name!r} entry point resolves to an App named "
            f"{app.name!r} — the entry-point name must match App.name"
        )
    return app
