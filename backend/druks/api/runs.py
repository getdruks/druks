from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Path, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from druks.accounts.context import current_account_id, current_conversation_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import (
    CannotContinue,
    ConversationDeleted,
    FilesRemoved,
    RunHasCurrentFile,
    RunIsCalled,
    RunNotActive,
    RunNotFailed,
    RunNotFound,
    RunNotLatest,
    RunNotStopped,
    SubjectBusy,
    SubjectDeleted,
    WorkflowBusy,
    agent_error_responses,
)
from druks.api.forwarding import WorkerAwareRoute, served_by_worker
from druks.api.schemas import (
    CancelRunResponse,
    ContinueRunResponse,
    IssuedSandboxSecretResponse,
    ResumeRequest,
    RetryRunResponse,
    RunDetailResponse,
)
from druks.catalog import Catalog
from druks.chat.models import Conversation
from druks.durable.enums import RunState
from druks.durable.exceptions import ContinueRefusedError, DefinitionError, RunOverlapError
from druks.durable.models import AgentCall, Artifact, Run
from druks.durable.reads import get_run_response, read_ask
from druks.events.feed import FeedItem
from druks.events.models import Event
from druks.manifests.runs import RunSteps
from druks.notifications.exceptions import AnswerNotAllowedError, InvalidChoiceError
from druks.notifications.services import validate_in_app_answer
from druks.registry import get_workflow
from druks.sandbox.models import IssuedSandboxSecret
from druks.teams.dependencies import require_run_access
from druks.workflows import Workflow

router = APIRouter(prefix="/api/runs", tags=["runs"], route_class=WorkerAwareRoute)


@router.get(
    "/{run}",
    response_model=RunDetailResponse,
    dependencies=[Depends(require_run_access)],
)
async def get_run(
    session: SessionDep,
    run_id: Annotated[str, Path(alias="run")],
    account: Annotated[Account, Depends(current_account)],
) -> RunDetailResponse:
    run = await session.get(Run, run_id, options=[selectinload(Run.agent_calls)])
    if not run:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    workflow = await Catalog.for_run(session, run)
    # Only the workflow of a manifest file names its steps and the types of their answers.
    details = {}
    texts, steps = {}, []
    if workflow and workflow.manifest:
        history = await RunSteps.read(session, workflow, run)
        details = await history.get_context(account)
        texts = history.list_texts()
        steps = await history.list_steps(account)
    retried = None
    if run.state == RunState.FAILED:
        is_visible = Run.is_visible_to(account, await Catalog.current(session))
        retried = await session.scalar(
            select(Run.id)
            .where(Run.retry_from == run.id, is_visible)
            .order_by(Run.created_at.desc())
            .limit(1)
        )
    return RunDetailResponse(
        **details,
        cost=(await AgentCall.list_costs(session, [run.id])).get(run.id),
        can_retry=not retried and run.id in await Run.list_retryable_ids(session, [run], account),
        retried=retried,
        started_by=run.started_by,
        phase=run.live_phase,
        phase_ends_at=run.live_phase_ends_at,
        subject=await run.get_subject(),
        # The question as the run stored it. ``/ask`` has it with the statuses of now.
        run=await get_run_response(run),
        approved=(await Run.approval_answers(session, [run])).get(run.id),
        documents=await Artifact.list_for_run(session, run.id),
        texts=texts,
        steps=steps,
        can_continue=not run.is_called and await run.has_changed_file(),
    )


@router.get("/{run}/ask", dependencies=[Depends(require_run_access)])
@served_by_worker
async def get_run_ask(
    session: SessionDep, run_id: Annotated[str, Path(alias="run")]
) -> dict | None:
    """The question that the run waits on, with each status in it as the run's app reads it
    now. None for a run that waits on no question."""
    run = await session.get(Run, run_id)
    if not run:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return await read_ask(session, run) if run.open_request else None


@router.get(
    "/{run}/events",
    response_model=list[FeedItem],
    dependencies=[Depends(require_run_access)],
)
async def list_run_events(
    session: SessionDep, run_id: Annotated[str, Path(alias="run")]
) -> list[Event]:
    run = await session.get(Run, run_id)
    if not run:
        raise RunNotFound(run_id)
    subject = await run.get_subject() or {}
    events = Event.select_for_run(
        run.id, subject=(subject.get("app"), subject.get("type"), subject.get("id")), limit=50
    )
    return list(await session.scalars(events))


@router.post(
    "/{run}/resume",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_run_access)],
)
@served_by_worker
async def resume_run(
    session: SessionDep, run_id: Annotated[str, Path(alias="run")], body: ResumeRequest
) -> None:
    # The in-app half of a gate: the operator answers the parked run from Druks
    # (external gates resume through their own webhook).
    run = await session.get(Run, run_id)
    if not run:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    if run.state != RunState.PARKED.value or not run.input_request:
        reason = "run is not waiting on an in-app decision"
        raise HTTPException(status.HTTP_409_CONFLICT, run.failure if run.is_replaced else reason)
    try:
        resume_payload = await validate_in_app_answer(
            session,
            run,
            account_id=current_account_id.get(),
            control=body.control,
            answers=body.answers,
            edits=body.edits,
            note=body.note,
        )
    except AnswerNotAllowedError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(error)) from error
    except InvalidChoiceError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    if await run.resume(**resume_payload):
        return
    # Another answer took the round, so the question is closed for this one.
    raise HTTPException(status.HTTP_409_CONFLICT, "run is not waiting on an in-app decision")


# The "agent" tag also derives each route below into an MCP tool: its docstring
# is the tool description and operation_id is the tool name — renaming one is a
# break, never a refactor side effect.


@router.post(
    "/{run}/cancel",
    operation_id="cancel_run",
    tags=["agent"],
    dependencies=[Depends(require_run_access)],
    openapi_extra={"x-idempotent": True},
    response_model=CancelRunResponse,
    response_model_by_alias=True,
    responses=agent_error_responses(RunNotFound("run-123"), RunNotActive("run-123")),
)
async def cancel_run(
    session: SessionDep,
    run_id: Annotated[
        str, Path(alias="run", description="The active run, from list_open_subjects.")
    ],
    reason: Annotated[
        str,
        Body(
            embed=True,
            min_length=1,
            max_length=500,
            description="The failure reason to record on the cancelled run.",
        ),
    ],
) -> CancelRunResponse:
    """Cancel an active run, recording the reason as its failure; a repeat
    cancel reports already_cancelled."""
    run = await session.get(Run, run_id)
    if not run:
        raise RunNotFound(run_id)
    if run.state == RunState.CANCELLED.value:
        return CancelRunResponse(run=run.id, result="already_cancelled")
    if not run.is_active:
        raise RunNotActive(run_id)
    await run.cancel(
        failure=reason,
        from_conversation_id=current_conversation_id.get(),
        is_operator_stop=True,
    )
    return CancelRunResponse(run=run.id, result="cancelled")


@router.post(
    "/{run}/retry",
    operation_id="retry_run",
    tags=["agent"],
    dependencies=[Depends(require_run_access)],
    openapi_extra={"x-destructive": False},
    response_model=RetryRunResponse,
    response_model_by_alias=True,
    responses=agent_error_responses(
        RunNotFound("run-123"),
        RunNotFailed("run-123"),
        FilesRemoved("run-123"),
        ConversationDeleted(),
        SubjectBusy("run-456"),
        SubjectDeleted(),
        RunNotLatest("run-123", "run-456"),
        WorkflowBusy("run-456"),
    ),
)
@served_by_worker
async def retry_run(
    session: SessionDep,
    run_id: Annotated[
        str, Path(alias="run", description="The failed run, from list_open_subjects.")
    ],
) -> RetryRunResponse:
    """Rerun a failed run from the step where it stopped, reusing the steps before it."""
    run = await session.get(Run, run_id)
    if not run:
        raise RunNotFound(run_id)
    if run.state != RunState.FAILED.value:
        raise RunNotFailed(run_id)
    try:
        workflow = await run.load_workflow()
    except DefinitionError as error:
        raise FilesRemoved(run_id) from error
    about = await _check_replaceable(session, run, workflow)
    message = f"**{await run.get_label()}** started again{about}."
    try:
        return RetryRunResponse(run=await run.retry(), message=message)
    except RunOverlapError as error:
        raise WorkflowBusy(error.run_id) from error


@router.post(
    "/{run}/continue",
    operation_id="continue_run",
    tags=["agent"],
    dependencies=[Depends(require_run_access)],
    openapi_extra={"x-destructive": False},
    response_model=ContinueRunResponse,
    response_model_by_alias=True,
    responses=agent_error_responses(
        RunNotFound("run-123"),
        RunNotStopped("run-123"),
        RunHasCurrentFile("run-123"),
        RunIsCalled("run-123"),
        CannotContinue(
            "run-123",
            "the run finished the step 'draft' where the current file has the step 'write'",
        ),
        ConversationDeleted(),
        SubjectBusy("run-456"),
        SubjectDeleted(),
        RunNotLatest("run-123", "run-456"),
        WorkflowBusy("run-456"),
    ),
)
@served_by_worker
async def continue_run(
    session: SessionDep,
    run_id: Annotated[
        str,
        Path(alias="run", description="The run that failed or waits, from list_open_subjects."),
    ],
) -> ContinueRunResponse:
    """Go on with a run of a Workflow file on the current version of the file, after someone
    changed it. The run failed, or it waits for a person. The steps that it finished stay, and
    the step where it stopped starts again. Use retry_run to run a failed run again on the
    version that it started on."""
    run = await session.get(Run, run_id)
    if not run:
        raise RunNotFound(run_id)
    if run.state not in (RunState.FAILED.value, RunState.PARKED.value):
        raise RunNotStopped(run_id)
    catalog = await Catalog.current(session)
    current = catalog.workflows.get(run.kind)
    if not current or not current.manifest:
        raise CannotContinue(run_id, "the current release has no file of its workflow")
    if run.is_called:
        raise RunIsCalled(run_id)
    if run.is_parked and not await run.has_changed_file():
        raise RunHasCurrentFile(run_id)
    about = await _check_replaceable(session, run, get_workflow(run.kind))
    message = f"**{await run.get_label()}** continues on the current file{about}."
    try:
        return ContinueRunResponse(run=await run.continue_on_current_file(), message=message)
    except ContinueRefusedError as error:
        raise CannotContinue(run_id, str(error)) from error
    except RunOverlapError as error:
        raise WorkflowBusy(error.run_id) from error


async def _check_replaceable(session: AsyncSession, run: Run, workflow: type[Workflow]) -> str:
    """Refuse a new run in place of ``run`` when its subject or its chat is gone, or when its
    subject has a later run. Return what the run is about, for a sentence that says so."""
    about = ""
    subject = await run.get_subject()
    if subject:
        row = await workflow.subject.get_or_none(id=subject["id"])
        if not row:
            raise SubjectDeleted()
        latest = await Run.get_latest_for_subject(
            session, subject["app"], subject["type"], subject["id"], kind=run.kind
        )
        if latest.id != run.id:
            raise SubjectBusy(latest.id) if latest.is_active else RunNotLatest(run.id, latest.id)
        about = f" for {row.key}"
    if run.conversation_id:
        conversation = await Conversation.get_locked(session, run.conversation_id)
        if not conversation.is_active:
            raise ConversationDeleted()
    return about


@router.get(
    "/{run}/secrets",
    operation_id="list_run_secrets",
    tags=["agent"],
    dependencies=[Depends(require_run_access)],
    response_model=list[IssuedSandboxSecretResponse],
    response_model_by_alias=True,
    responses=agent_error_responses(RunNotFound("run-123")),
)
async def list_run_secrets(
    session: SessionDep,
    run_id: Annotated[str, Path(alias="run", description="A run, from list_open_subjects.")],
) -> list[IssuedSandboxSecret]:
    """The secrets that the sandboxes of a run got from Druks, oldest first, never a value.
    Each line names the sandbox and the secret. It gives a fingerprint and the expiry of
    the value and the vault row that keeps a minted token, or the reason that the sandbox
    got no value. A sandbox that gets the same value again adds no line. A secret that a
    sandbox did not ask for has no line. Use it when a run fails at a clone, a push, or a
    call to a service."""
    if not await session.get(Run, run_id):
        raise RunNotFound(run_id)
    return await IssuedSandboxSecret.list_for_run(session, run_id)
