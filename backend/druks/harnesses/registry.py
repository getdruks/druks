from . import claude, codex, opencode, pi  # noqa: F401 — load harnesses so they enrol
from .base import Harness


def get_harnesses() -> tuple[type[Harness], ...]:
    """The registry: every ``Harness`` subclass, sorted by name for a stable
    order. The harness modules are imported above so the subclasses are
    enrolled."""
    return tuple(sorted(Harness.__subclasses__(), key=lambda harness: harness.name))


def get_harness(name: str) -> type[Harness] | None:
    """The harness registered under ``name``, or None."""
    for harness in get_harnesses():
        if harness.name == name:
            return harness


def get_provider_harness(provider_id: str) -> type[Harness] | None:
    """The harness that runs only the models of the provider, or None."""
    for harness in get_harnesses():
        if harness.provider == provider_id:
            return harness
