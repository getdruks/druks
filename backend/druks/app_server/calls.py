"""What core asked the app server for: the next step of a run, or one of its
other requests, such as a route of an app."""

from contextvars import ContextVar
from typing import Self

from pydantic import RootModel
from pydantic_core import to_jsonable_python
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from druks.durable.engine import step_session
from druks.durable.exceptions import WorkflowError

from . import schemas
from .exceptions import NotInAppServerError, StartUnconfirmedError
from .models import Action


class AppServerCall:
    """One call of core. The actions that it saves have its ``id``."""

    # The webhook delivery that core asks about.
    delivery: dict | None = None
    # What an action keeps of the event that a subscriber takes.
    event: dict | None = None

    def __init__(
        self,
        id: str,
        *,
        account_id: str | None,
        overrides: dict,
        agents: list[schemas.AgentCopy],
    ) -> None:
        self.id = id
        self.account_id = account_id
        self.overrides = overrides
        # The public agents, for an app with a field of the type ``agent``.
        self.agents = agents

    def get_app_name(self) -> str | None:
        """The name of the app that core called. None for a Workflow file."""
        raise NotImplementedError

    def get_overrides(self, app_name: str) -> dict:
        """The settings of ``app_name`` that an operator changed, by name."""
        if app_name == self.get_app_name():
            return self.overrides
        raise NotInAppServerError(
            f"The settings of the app {app_name} are not available here: the app server has "
            "only those of the app that Druks called."
        )

    async def save_action(
        self, session: AsyncSession, op: str, name: str, **fields: object
    ) -> None:
        """Save the operation ``op``, which core does after the call. It commits with the
        writes of ``session``, so an app server that stops loses both or none."""
        try:
            fields = to_json_value(fields)
        except ValueError as error:
            raise WorkflowError(
                f"The app server cannot save {op} {name} as JSON: {error}. Pass plain values."
            ) from error
        session.add(
            Action(
                call_id=self.id,
                app=self.get_app_name(),
                account_id=self.account_id,
                delivery=self.delivery,
                event=self.event,
                op=op,
                name=name,
                fields=fields,
            )
        )
        await session.flush()

    async def list_actions(self) -> list[dict]:
        """The actions of this call that core did not do yet."""
        async with step_session() as session:
            return [action.dump() for action in await Action.list_for_call(session, self.id)]


class RouteCall(AppServerCall):
    """A call of core that is not a step of a run: for a route, a page, a board, a webhook, an
    event or the settings."""

    def __init__(
        self,
        id: str,
        *,
        label: str,
        app_name: str | None,
        account_id: str | None,
        overrides: dict,
        agents: list[schemas.AgentCopy],
        refuses_starts: bool,
        caller: dict,
        needs: schemas.PageNeeds | None = None,
    ) -> None:
        super().__init__(id, account_id=account_id, overrides=overrides, agents=agents)
        # What a line of the log calls it.
        self.label = label
        self.app_name = app_name
        # These three are as in a ``RouteRequest``.
        self.refuses_starts = refuses_starts
        self.caller = caller
        self.needs = needs
        # The workflow whose start the person of the chat must confirm first.
        self.unconfirmed_start = ""
        # The subjects of the page whose statuses core puts in the answer, by their mark.
        self.marked_subjects: dict[str, tuple[str, str]] = {}
        # The same for the lines of each ``SubjectActivity``: its subject, its limit, and the
        # related subjects that the caller sees, each with its key.
        self.marked_activity: dict[str, dict] = {}

    @classmethod
    def from_request(cls, request: schemas.RouteRequest) -> Self:
        return cls(
            request.id,
            label=f"{request.method} {request.path}",
            app_name=request.app,
            account_id=request.account_id,
            overrides=request.overrides,
            agents=request.copies.agents,
            refuses_starts=request.refuses_starts,
            caller=request.caller,
            needs=request.needs,
        )

    def get_app_name(self) -> str | None:
        return self.app_name

    async def save_start(self, session: AsyncSession, kind: str, **fields: object) -> str:
        """Save the start of a run of ``kind``, and return the id that the run gets."""
        if self.refuses_starts:
            self.unconfirmed_start = kind
            raise StartUnconfirmedError(f"The person did not confirm the start of {kind}.")
        run_id = str(uuid7())
        await self.save_action(session, "start", kind, run_id=run_id, caller=self.caller, **fields)
        return run_id

    def mark_statuses(
        self, subjects: list[tuple[str, str]]
    ) -> dict[tuple[str, str], RootModel[str]]:
        """A mark for the status of each subject. Core has the runs, and puts the status in
        the place of the mark."""
        # Only core and this call know the id, so no text of an app is a mark by accident.
        self.marked_subjects = {
            f"status:{self.id}:{index}": subject for index, subject in enumerate(subjects)
        }
        return {subject: RootModel[str](mark) for mark, subject in self.marked_subjects.items()}

    def mark_activity(
        self, subject: tuple[str, str], limit: int, related_keys: dict[tuple[str, str], str]
    ) -> str:
        """A mark for the lines of a ``SubjectActivity``. Core has the events, and puts the
        lines in the place of the mark."""
        mark = f"activity:{self.id}:{len(self.marked_activity)}"
        self.marked_activity[mark] = {
            "subject": subject,
            "limit": limit,
            "related": [(*related, key) for related, key in related_keys.items()],
        }
        return mark


class WebhookCall(RouteCall):
    """A question of core about a request to a webhook."""

    request: schemas.WebhookRequest

    @classmethod
    def from_request(cls, request: schemas.WebhookRequest) -> Self:
        webhook_call = super().from_request(request)
        webhook_call.request = request
        webhook_call.delivery = request.delivery.model_dump() if request.delivery else None
        return webhook_call


# The call that the app server answers now. It is None in web and in a step.
current_route_call: ContextVar[RouteCall | None] = ContextVar("current_route_call", default=None)


def get_page_needs() -> schemas.PageNeeds | None:
    """What core sent for the page that the app server makes. None in web."""
    route_call = current_route_call.get()
    return route_call.needs if route_call else None


def to_json_value(value: object) -> object:
    """``value`` as plain JSON values. JSON has no NaN and no infinity, and they become
    null."""
    return to_jsonable_python(value, inf_nan_mode="null")
