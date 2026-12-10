"""The events of a ticket. Each tracker fills the same class, and names itself in
``source``. A field that a tracker has no value for is None."""

from druks.webhooks import WebhookEvent


class TicketEvent(WebhookEvent):
    """The fields of each ticket event: the ticket as it is after the change."""

    source: str
    ticket_id: str
    identifier: str
    title: str
    url: str
    project_name: str | None
    labels: list[str] | None
    team: str | None
    actor_id: str | None


class TicketCreated(TicketEvent):
    name = "ticket.created"


class TicketUpdated(TicketEvent):
    name = "ticket.updated"


class TicketCommented(TicketEvent):
    name = "ticket.commented"
    comment_id: int | str
    body: str
    author: str | None
    author_is_bot: bool | None
    author_can_write: bool | None
    parent_id: str | None


class TicketTransitioned(TicketEvent):
    name = "ticket.transitioned"
    status: str
    assignee_id: str | None
    assignee_email: str | None
    assignee_name: str | None
