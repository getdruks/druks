import copyreg
from typing import Any


class DruksError(Exception):
    """Base of every druks exception. Pickle rebuilds one from its args and
    attributes without a constructor call, so a DBOS step replays the error
    it recorded."""

    def __reduce__(self) -> tuple[Any, ...]:
        return copyreg.__newobj__, (type(self),), {"args": self.args, **vars(self)}


class ValidationError(DruksError):
    """A person's input is refused. The message says why."""


class PermissionDenied(DruksError):
    """An account may not do this. The message says why."""


class DetachedRowError(DruksError):
    """A row was used outside the session that loaded it."""

    def __init__(self, model: str) -> None:
        super().__init__(f"A {model} row is not loaded in a session. Read it where it is used.")


class LockHeldError(DruksError):
    """``lock(blocking=False)`` found another holder."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Lock {name!r} has a holder. Try again after the holder releases it.")


class LockLostError(DruksError):
    """The holder lost the lock before its block ended."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Lock {name!r} left its holder before the work ended. Run it again.")


class SessionNotBoundError(DruksError):
    """``db_session()`` ran on a task that holds no session."""

    def __init__(self) -> None:
        super().__init__(
            "No database session is bound to this task. "
            "Read inside a @step, a dispatch(), or a request."
        )


class SettingsNotConfiguredError(DruksError):
    """``get_settings()`` ran before the process configured its settings."""

    def __init__(self) -> None:
        super().__init__("Settings are not configured. Configure them when the process starts.")


class UnknownMachineError(DruksError):
    """A sandbox names a machine that druks.toml does not declare."""

    def __init__(self, machine: str, machines: list[str]) -> None:
        super().__init__(
            f"druks.toml declares no machine {machine!r}. The machines are: "
            f"{', '.join(machines) or 'none'}. Declare it in [sandbox.machines], or name "
            "one of them."
        )


class AppsNotRegisteredError(DruksError):
    """``iter_apps()`` ran before the process registered its apps."""

    def __init__(self) -> None:
        super().__init__("Apps are not registered. Register them when the process starts.")


class RegistryUnavailableError(DruksError):
    """``web`` read the registry of the installed code."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"This process loads no installed app, so it cannot read its {name}. Read the "
            "record in druks.catalog, or mark the route with @served_by_worker."
        )


class ObjectNotFound(DruksError):
    """Nothing matches the values a read asked for."""

    def __init__(self, model: str, fields: dict[str, object]) -> None:
        match = ", ".join(f"{name} {value}" for name, value in fields.items())
        super().__init__(f"No {model} with {match}")
