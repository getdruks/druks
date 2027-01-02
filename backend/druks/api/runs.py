from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Path, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from druks.accounts.context import current_account_id, current_conversation_id
from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import (
    ConversationDeleted,
    FilesRemoved,
    RunNotActive,
    RunNotFailed,
    RunNotFound,
    RunNotLatest,
    SubjectBusy,
    SubjectDeleted,
    agent_error_responses,
)
from druks.api.forwarding import WorkerAwareRoute, served_by_worker
from druks.api.schemas import (
    CancelRunResponse,
    IssuedSandboxSecretResponse,
    ResumeRequest,
    RetryRunResponse,
    RunDetailResponse,
)
from druks.catalog import Catalog
from druks.chat.models import Conversation
from druks.durable.enums import RunState
from druks.durable.models import Artifact, Run
from druks.durable.reads import get_run_response, read_ask
from druks.events.feed import FeedItem
from druks.events.models import Event
from druks.manifests.workflow_pages import list_steps, list_texts
from druks.notifications.exceptions import AnswerNotAllowedError, InvalidChoiceError
from druks.notifications.services import validate_in_app_answer
from druks.registry import get_workflow
from druks.sandbox.models import IssuedSandboxSecret
from druks.teams.dependencies import require_run_access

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
    texts, steps = {}, []
    if workflow and workflow.manifest:
        records = await Catalog.records_of_run(session, run)
        texts = await list_texts(session, workflow, run.id, records)
        steps = await list_steps(session, workflow, run, account)
    return RunDetailResponse(
        subject=await run.get_subject(),
        # The question as the run stored it. ``/ask`` has it with the statuses of now.
        run=await get_run_response(run),
        documents=await Artifact.list_for_run(session, run.id),
        texts=texts,
        steps=steps,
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
    return await read_ask(session, run) if run.input_request else None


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
        raise HTTPException(status.HTTP_409_CONFLICT, "run is not waiting on an in-app decision")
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
    has_its_files = Run.has_its_files(await Catalog.current(session))
    if not await session.scalar(select(has_its_files).where(Run.id == run_id)):
        raise FilesRemoved(run_id)

    label = await run.get_label()
    message = f"**{label}** started again."
    subject = await run.get_subject()
    if subject:
        row = await get_workflow(run.kind).subject.get_or_none(id=subject["id"])
        if not row:
            raise SubjectDeleted()
        latest = await Run.get_latest_for_subject(
            session, subject["app"], subject["type"], subject["id"], kind=run.kind
        )
        if latest.is_active:
            raise SubjectBusy(latest.id)
        if latest.id != run.id:
            raise RunNotLatest(run_id, latest.id)
        message = f"**{label}** started again for {row.key}."

    if run.conversation_id:
        conversation = await Conversation.get_locked(session, run.conversation_id)
        if not conversation.is_active:
            raise ConversationDeleted()
    return RetryRunResponse(run=await run.retry(), message=message)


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
