import copyreg
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from druks.settings import Machine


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


class NoMachineFitsError(DruksError):
    """No machine of the installation fits the size that a rig asks for."""

    def __init__(
        self, box: str, *, cpu: int | None, memory_gb: int | None, machines: dict[str, "Machine"]
    ) -> None:
        size = " and ".join(
            f"{value}{unit}" for value, unit in ((cpu, " cpu"), (memory_gb, " GB")) if value
        )
        listed = ", ".join(f"{name} ({machine})" for name, machine in machines.items())
        super().__init__(
            f"No machine fits the box {box} at {size}. The machines are: {listed}. Ask for "
            "a smaller size, or add a machine that fits."
        )


class UnknownBoxError(DruksError):
    """``[sandbox.pins]`` names a box that the installation does not have."""

    def __init__(self, unknown: list[str], boxes: list[str]) -> None:
        super().__init__(
            f"druks.toml: [sandbox.pins] names the box {', '.join(unknown)}, which this "
            f"installation does not have. The boxes are: {', '.join(boxes)}. Fix the name."
        )


class AppsNotRegisteredError(DruksError):
    """``iter_apps()`` ran before the process registered its apps."""

    def __init__(self) -> None:
        super().__init__("Apps are not registered. Register them when the process starts.")


class ObjectNotFound(DruksError):
    """Nothing matches the values a read asked for."""

    def __init__(self, model: str, fields: dict[str, object]) -> None:
        match = ", ".join(f"{name} {value}" for name, value in fields.items())
        super().__init__(f"No {model} with {match}")
