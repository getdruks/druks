# The durable read side: every query that composes rows into response shapes.
# Schemas stay pure projections. Routes call in here.
import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.database import session_scope
from druks.durable.exceptions import AgentCallNotFound
from druks.durable.live import keepalive_comment, serialize_model_event
from druks.registry import get_app

from .enums import TERMINAL_STATES, RunState
from .models import AgentCall, Artifact, Run
from .schemas import (
    ActiveRunResponse,
    AgentCallFiles,
    AgentCallResponse,
    ArtifactFile,
    RunResponse,
    SubjectResponse,
    SubjectStatus,
    SubjectSummary,
    TextSlice,
    TranscriptChunk,
)

if TYPE_CHECKING:
    from druks.catalog.records import WorkflowRecord
    from druks.workflows import Workflow

_TRANSCRIPT_POLL_SECONDS = 0.5
_TRANSCRIPT_KEEPALIVE_SECONDS = 15.0
_TERMINAL_CALL_STATES = {"succeeded", "failed", "abandoned"}


async def get_agent_call_files(session: AsyncSession, call_id: str) -> AgentCallFiles:
    call = await AgentCall.get(session, call_id)
    layout = call.artifact_layout

    def named(path: Path) -> ArtifactFile | None:
        if path.is_file():
            stat = path.stat()
            return ArtifactFile(
                name=path.name,
                size_bytes=stat.st_size,
                updated_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            )

    return AgentCallFiles(
        prompt=named(layout.prompt),
        response=named(layout.output),
        metadata=named(layout.metadata),
        manifest=named(layout.manifest),
        stdout=named(layout.transcript),
        stderr=named(layout.stderr),
        artifact=await Artifact.get_for_call(session, call.id),
    )


async def list_subject_timeline(
    session: AsyncSession, subject_app: str, subject_type: str, subject_id: str
) -> list[RunResponse]:
    # The subject's whole timeline: every run about it, oldest first, each
    # with its agent calls.
    runs = await Run.list_for_subject(
        session, subject_app, subject_type, subject_id, include_calls=True
    )
    return await _timeline(runs)


async def get_subject_status(
    session: AsyncSession,
    subject_app: str,
    subject_type: str,
    subject_id: str,
    *,
    workflows: "Sequence[type[Workflow] | WorkflowRecord]",
    account: Account | None = None,
) -> SubjectStatus:
    identity = (subject_app, subject_type, subject_id)
    statuses = await get_statuses_for_subjects(
        session, [identity], workflows=workflows, account=account
    )
    return statuses[identity]


async def get_subject_statuses(
    session: AsyncSession,
    subject_app: str,
    subject_type: str,
    subject_ids: list[str],
    *,
    workflows: "Sequence[type[Workflow] | WorkflowRecord]",
    account: Account | None = None,
) -> dict[str, SubjectStatus]:
    """The status of every subject on a board, keyed by subject id — one read of the
    status runs for the whole page."""
    statuses = await get_statuses_for_subjects(
        session,
        [(subject_app, subject_type, subject_id) for subject_id in subject_ids],
        workflows=workflows,
        account=account,
    )
    return {
        subject_id: statuses[(subject_app, subject_type, subject_id)] for subject_id in subject_ids
    }


async def get_statuses_for_subjects(
    session: AsyncSession,
    identities: list[tuple[str, str, str]],
    *,
    workflows: "Sequence[type[Workflow] | WorkflowRecord]",
    account: Account | None = None,
) -> dict[tuple[str, str, str], SubjectStatus]:
    """The status of each ``(subject_app, subject_type, subject_id)`` from the runs of
    ``workflows``, keyed by it — one read of the status runs for subjects of any type.
    ``account`` is the caller. Their question comes first. A person who can see a
    failed run and use its workflow can retry it."""
    found = await Run.get_status_runs_for_subjects(
        session, identities, workflows=workflows, account=account
    )
    runs = [run for run, _ in found.values()]
    retryable = await Run.list_retryable_ids(session, runs, account)
    decisions = await Run.approval_answers(session, runs)
    catalog = await Catalog.current(session)
    statuses = {}
    for identity in identities:
        run, needs_answer = found.get(identity, (None, False))
        status = _status(run, retryable, catalog)
        if run and run.input_request and status.gate:
            status.is_approval = bool(run.input_request.get("approves"))
            if account and not needs_answer:
                status.waiting_for = run.input_request.get("approver") or run.account.username
        if run:
            status.approved = decisions.get(run.id)
        statuses[identity] = status
    return statuses


async def get_subject_response(
    session: AsyncSession,
    subject_app: str,
    subject_type: str,
    subject_id: str,
    *,
    summary: SubjectSummary,
    workflows: "Sequence[type[Workflow]]",
    account: Account,
) -> SubjectResponse:
    identity = (subject_app, subject_type, subject_id)
    runs = await Run.list_for_subject(session, *identity, workflows=workflows, include_calls=True)
    statuses = await get_statuses_for_subjects(
        session, [identity], workflows=workflows, account=account
    )
    return SubjectResponse(
        summary=summary,
        status=statuses[identity],
        timeline=await _timeline(runs),
    )


async def list_active_runs_for_conversation(
    session: AsyncSession, conversation_id: str
) -> list[ActiveRunResponse]:
    """The runs of the conversation that still work or wait, each with what it does
    now: the runs that it started, and the run that Druks made it for."""
    return [
        ActiveRunResponse(
            id=run.id,
            label=await run.get_label(),
            state=run.state,
            subject_key=run.subject_key,
            agent_label=run.running_agent,
            phase=run.live_phase,
            phase_ends_at=run.live_phase_ends_at,
        )
        for run in await Run.list_active_for_conversation(session, conversation_id)
    ]


async def _timeline(runs: list[Run]) -> list[RunResponse]:
    ordered_runs = sorted(runs, key=lambda run: (run.created_at, run.id))
    return [
        await get_run_response(
            run, ask=await read_ask(run.session, run) if run.open_request else None
        )
        for run in ordered_runs
    ]


async def read_ask(session: AsyncSession, run: Run) -> dict:
    """The ask that ``run`` is parked on, as Druks shows it. The run's app reads an ask
    whose context holds blocks, so that each status in them holds where the work on its
    subject stands at this read."""
    workflow = await Catalog.for_run(session, run)
    match run.input_request:
        # A context of text holds no blocks, and an ask with no blocks needs no app. A
        # Workflow file has no app, and its ask holds no status.
        case {"presentation": "in_app", "context": [_, *_]} if workflow.app:
            return await get_app(workflow.app).read_ask(session, run)
    return await run.get_ask()


async def get_run_response(run: Run, *, ask: dict | None = None) -> RunResponse:
    """The run as Druks shows it. ``ask`` is its question as ``read_ask`` gives it. With
    none, the answer has the question as the run stored it."""
    # Chat imports the durable package.
    from druks.chat.workflows import RunTask  # noqa: PLC0415

    if run.open_request and not ask:
        ask = await run.get_ask()
    tasks = RunTask.list_tasks([run])
    workflow = await Catalog.for_run(run.session, run)
    return RunResponse.from_run(run, workflow).model_copy(
        update={"input_request": ask, **tasks.get(run.id, {})}
    )


def _status(status_run: Run | None, retryable_run_ids: set[str], catalog: Catalog) -> SubjectStatus:
    # Facts only. The app's UI renders its copy from them.
    if not status_run:
        # The subject has no status run. It wears no run's state.
        return SubjectStatus()
    # A parked run is always the active one (ACTIVE_STATES). The status run
    # alone decides parked-ness.
    is_parked = status_run.state == RunState.PARKED.value
    # ``agent`` is the *running* run's latest agent. A parked run's calls are
    # history, not the current step. ``gate`` is the inverse. Only a parked
    # run's input_gate is a live ask (a timed-out run keeps the stale column).
    agent = None
    if not is_parked and status_run.agent_calls:
        agent = status_run.agent_calls[-1].agent
    finished_at = None
    if status_run.state in TERMINAL_STATES:
        finished_at = status_run.updated_at
    return SubjectStatus(
        state=RunState(status_run.state),
        run=status_run.id,
        kind=status_run.kind,
        label=catalog.workflows[status_run.kind].label,
        can_retry=status_run.id in retryable_run_ids,
        agent=agent,
        gate=status_run.input_gate if is_parked else None,
        failure=status_run.failure_message,
        reason=status_run.failure_code,
        triggered_at=status_run.created_at,
        finished_at=finished_at,
        account_username=status_run.account.username,
        phase=status_run.live_phase,
        phase_ends_at=status_run.live_phase_ends_at,
    )


def read_slice(path: Path, *, offset: int, limit: int) -> TextSlice:
    # A bounded byte window of a text file. A multibyte character split at a
    # window seam shows one �. The live tail below does the same. A negative
    # offset reads the tail. A missing file is an empty eof slice.
    if not path.exists():
        return TextSlice(offset=0, next_offset=0, eof=True, has_earlier=False, text="")
    size = path.stat().st_size
    if offset < 0:
        offset = max(size + offset, 0)
    with path.open("rb") as handle:
        handle.seek(offset)
        payload = handle.read(limit)
    next_offset = offset + len(payload)
    return TextSlice(
        offset=offset,
        next_offset=next_offset,
        eof=next_offset >= size,
        has_earlier=offset > 0,
        text=payload.decode("utf-8", errors="replace"),
    )


def read_transcript_chunk(
    call: AgentCall,
    stream: Literal["stdout", "stderr"],
    *,
    offset: int,
    limit: int,
) -> TranscriptChunk:
    # One paginated slice of an agent call's stdout/stderr log — the initial
    # backfill before the live tail takes over. An empty eof chunk while the call
    # has produced no log yet. The platform owns the log path.
    path = call.get_stream_path(stream)
    if not path:
        return TranscriptChunk(
            call_id=call.id, stream=stream, offset=offset, next_offset=offset, eof=True, text=""
        )
    piece = read_slice(path, offset=offset, limit=limit)
    return TranscriptChunk(
        call_id=call.id,
        stream=stream,
        offset=piece.offset,
        next_offset=piece.next_offset,
        eof=piece.eof,
        text=piece.text,
    )


async def stream_transcript(
    engine: Engine,
    call_id: str,
    stream: Literal["stdout", "stderr"],
    *,
    offset: int = 0,
    poll_interval: float = _TRANSCRIPT_POLL_SECONDS,
    keepalive_interval: float = _TRANSCRIPT_KEEPALIVE_SECONDS,
) -> AsyncIterator[str]:
    # Tail an agent call's log from ``offset``, emitting each new slice as a
    # ``transcript.chunk`` and closing with ``agent_call.finished`` once the call reaches
    # a terminal state. The platform owns the call's log. An app supplies only the
    # call id — no resolver, no poll loop. Keepalive comments cover idle ticks. Each poll
    # re-derives the call's status off its run. A call left unfinished when its run
    # went terminal reads "abandoned" and closes the stream on the next tick.
    elapsed = 0.0
    last_keepalive = 0.0
    while True:
        async with session_scope(engine) as session:
            try:
                call = await AgentCall.get(session, call_id)
            except AgentCallNotFound:
                return
            path = call.get_stream_path(stream)
            summary = AgentCallResponse.model_validate(call)

        if path and path.exists():
            size = path.stat().st_size
            if size > offset:
                with path.open("rb") as handle:
                    handle.seek(offset)
                    payload = handle.read(size - offset)
                if payload:
                    yield serialize_model_event(
                        "transcript.chunk",
                        TranscriptChunk(
                            call_id=call_id,
                            stream=stream,
                            offset=offset,
                            next_offset=offset + len(payload),
                            eof=False,
                            text=payload.decode("utf-8", errors="replace"),
                        ),
                    )
                    offset += len(payload)

        if summary.status in _TERMINAL_CALL_STATES:
            yield serialize_model_event("agent_call.finished", summary)
            return

        if elapsed - last_keepalive >= keepalive_interval:
            yield keepalive_comment()
            last_keepalive = elapsed

        try:
            await asyncio.sleep(poll_interval)
        except asyncio.CancelledError:
            return
        elapsed += poll_interval
