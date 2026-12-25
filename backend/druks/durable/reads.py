# The durable read side: every query that composes rows into response shapes.
# Schemas stay pure projections. Routes call in here.
import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.database import session_scope
from druks.durable.exceptions import AgentCallNotFound
from druks.durable.live import keepalive_comment, serialize_model_event
from druks.events.models import Event
from druks.registry import get_app, get_workflow
from druks.ui.blocks import iter_parts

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
    get_display_label,
)

if TYPE_CHECKING:
    from druks.apps import App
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
    session: AsyncSession, subject_type: str, subject_id: str
) -> list[RunResponse]:
    # The subject's whole timeline: every run about it, oldest first, each
    # with its agent calls.
    runs = await Run.list_for_subject(session, subject_type, subject_id, include_calls=True)
    return await _timeline(runs)


async def get_subject_status(
    session: AsyncSession,
    subject_type: str,
    subject_id: str,
    *,
    workflows: "Sequence[type[Workflow]]",
    account: Account | None = None,
) -> SubjectStatus:
    statuses = await get_statuses_for_subjects(
        session, [(subject_type, subject_id)], workflows=workflows, account=account
    )
    return statuses[(subject_type, subject_id)]


async def get_subject_statuses(
    session: AsyncSession,
    subject_type: str,
    subject_ids: list[str],
    *,
    workflows: "Sequence[type[Workflow]]",
    account: Account | None = None,
) -> dict[str, SubjectStatus]:
    """The status of every subject on a board, keyed by subject id — one read of the
    status runs for the whole page."""
    statuses = await get_statuses_for_subjects(
        session,
        [(subject_type, subject_id) for subject_id in subject_ids],
        workflows=workflows,
        account=account,
    )
    return {subject_id: statuses[(subject_type, subject_id)] for subject_id in subject_ids}


async def get_statuses_for_subjects(
    session: AsyncSession,
    identities: list[tuple[str, str]],
    *,
    workflows: "Sequence[type[Workflow]]",
    account: Account | None = None,
) -> dict[tuple[str, str], SubjectStatus]:
    """The status of each ``(subject_type, subject_id)`` from the runs of
    ``workflows``, keyed by it — one read of the status runs for subjects of any type.
    ``account`` is the caller. Their question comes first. A person who can see a
    failed run and use its workflow can retry it."""
    status_runs = await Run.get_status_runs_for_subjects(
        session, identities, workflows=[workflow.kind for workflow in workflows], account=account
    )
    retryable_run_ids = await Run.list_retryable_ids(session, status_runs.values(), account)
    return {
        identity: _status(status_runs.get(identity), retryable_run_ids) for identity in identities
    }


async def get_activity_for_blocks(
    session: AsyncSession, app: "type[App]", blocks: list[ui.Block], account: Account | None
) -> dict[tuple[str, str], list[dict]]:
    """What happened to the subject of each ``SubjectActivity`` in ``blocks``, by the
    identity of that subject, for ``account``, newest first. A subject that the account
    cannot see has nothing. Each entry holds ``when``, the ``topic`` and the ``facts`` of
    one event, and the label of its workflow and of what that workflow is about. An
    entry of a related subject, as ``list_related_subjects`` gives them, has its key and
    its identity in ``row``. The block writes the sentence and the link."""
    # Two blocks can show one subject with two limits. One read serves the longer one.
    limits = {}
    for block in iter_parts(blocks, ui.SubjectActivity):
        identity = (block.subject.subject_type, block.subject.subject_id)
        limits[identity] = max(limits.get(identity, 0), block.limit)
    subject_classes = {subject.subject_type: subject for subject in app.subjects()}
    activity = {}
    for identity, limit in limits.items():
        subject_type, subject_id = identity
        entries = activity[identity] = []
        # A block can name a subject of another app. This app has no facts about it.
        subject_class = subject_classes.get(subject_type)
        if not subject_class:
            continue
        subject = await subject_class.get_or_none(id=subject_id)
        if not subject or not subject.is_visible_to(account):
            continue
        related = {
            (row.subject_type, str(row.id)): row
            for row in await subject.list_related_subjects(account)
        }
        statement = Event.select_activity(app.name, [identity, *related], limit)
        for event in await session.scalars(statement):
            kind = event.payload["kind"]
            entry = {
                "when": event.created_at.isoformat(),
                "topic": event.type,
                "facts": event.payload,
                "workflow_label": get_display_label(kind),
                "subject_label": get_display_label(event.subject_type),
            }
            # An old fact can outlive its workflow, or what its workflow was about.
            if workflow := get_workflow(kind):
                entry["workflow_label"] = workflow.get_label()
                entry["subject_label"] = workflow.get_subject_label() or entry["subject_label"]
            if row := related.get((event.subject_type, event.subject_id)):
                entry["row"] = {
                    "key": row.key,
                    "subject": {"subject_type": event.subject_type, "subject_id": event.subject_id},
                }
            entries.append(entry)
    return activity


async def get_subject_response(
    session: AsyncSession,
    subject_type: str,
    subject_id: str,
    *,
    summary: SubjectSummary,
    workflows: Sequence[str],
    account: Account,
) -> SubjectResponse:
    runs = await Run.list_for_subject(
        session, subject_type, subject_id, workflows=workflows, include_calls=True
    )
    status_runs = await Run.get_status_runs_for_subjects(
        session, [(subject_type, subject_id)], workflows=workflows, account=account
    )
    retryable_run_ids = await Run.list_retryable_ids(session, status_runs.values(), account)
    return SubjectResponse(
        summary=summary,
        status=_status(status_runs.get((subject_type, subject_id)), retryable_run_ids),
        timeline=await _timeline(runs),
    )


async def list_active_runs_for_conversation(
    session: AsyncSession, conversation_id: str
) -> list[ActiveRunResponse]:
    """The runs that the conversation started and that still work or wait, each with
    what it does now."""
    return [
        ActiveRunResponse.model_validate(run)
        for run in await Run.list_active_for_conversation(session, conversation_id)
    ]


async def _timeline(runs: list[Run]) -> list[RunResponse]:
    ordered = sorted(runs, key=lambda run: (run.created_at, run.id))
    return [await get_run_response(run) for run in ordered]


async def read_ask(session: AsyncSession, run: Run) -> dict:
    """The ask that ``run`` is parked on, as Druks shows it. The run's app reads an ask
    whose context holds blocks, so that each status in them holds where the work on its
    subject stands at this read."""
    match run.input_request:
        # A context of text holds no blocks, and an ask with no blocks needs no app. A
        # Workflow file has no app, and its ask holds no status.
        case {"presentation": "in_app", "context": [_, *_]} if run.app:
            return await get_app(run.app).read_ask(session, run)
    return await run.get_ask()


async def get_run_response(run: Run) -> RunResponse:
    ask = await read_ask(run.session, run) if run.input_request else None
    return RunResponse.model_validate(run).model_copy(update={"input_request": ask})


def _status(status_run: Run | None, retryable_run_ids: set[str]) -> SubjectStatus:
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
        label=status_run.workflow.get_label(),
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
