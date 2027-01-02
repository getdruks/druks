from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple


class Delivery(NamedTuple):
    """A webhook delivery: its provider, the key that tells it from another delivery, and
    the provider's id for the person whose request it is."""

    provider: str
    key: str | None
    actor_id: str | None


# The request's authenticated account, stamped by the auth gate — Workflow.start
# reads it so a browser-origin run attributes itself without route ceremony.
current_account_id: ContextVar[str | None] = ContextVar("current_account_id", default=None)
# The webhook delivery that Druks handles. Workflow.start reads it.
current_delivery: ContextVar[Delivery | None] = ContextVar("current_delivery", default=None)
# The chat conversation an agent's tool call came from. The same gate checks that
# the account owns it, and Workflow.start records it as the run's conversation.
current_conversation_id: ContextVar[str | None] = ContextVar(
    "current_conversation_id", default=None
)
current_schedule_id: ContextVar[str | None] = ContextVar("current_schedule_id", default=None)
current_schedule_item: ContextVar[dict | None] = ContextVar("current_schedule_item", default=None)
# Whether the person confirmed what a tool starts from their chat.
current_start_confirmed: ContextVar[bool] = ContextVar("current_start_confirmed", default=False)
# The scope of the key that the request authenticated with, stamped by the auth gate. A
# lookup of chats, reminders, and schedules then finds only the chats of that scope's box.
current_key_scope: ContextVar[str | None] = ContextVar("current_key_scope", default=None)

# What a start reads of the request that it follows. Each other context variable of Druks
# is for the code of one request or of one run, and no subscriber reads it.
_ORIGIN: tuple[ContextVar, ...] = (
    current_account_id,
    current_conversation_id,
    current_schedule_id,
    current_schedule_item,
    current_start_confirmed,
    current_key_scope,
)


def get_origin() -> dict:
    """The request or the delivery that runs now, as JSON. A signal carries it to the
    worker, where ``follow_origin`` puts it back."""
    delivery = current_delivery.get()
    return {
        **{variable.name: variable.get() for variable in _ORIGIN},
        current_delivery.name: delivery and delivery._asdict(),
    }


@contextmanager
def follow_origin(origin: dict) -> Iterator[None]:
    """Each start inside belongs to the request or the delivery that ``get_origin`` read."""
    delivery = origin[current_delivery.name]
    tokens = [(variable, variable.set(origin[variable.name])) for variable in _ORIGIN]
    tokens.append((current_delivery, current_delivery.set(delivery and Delivery(**delivery))))
    try:
        yield
    finally:
        for variable, token in tokens:
            variable.reset(token)
