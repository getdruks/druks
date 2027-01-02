from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.context import current_account_id
from druks.accounts.models import Account
from druks.api.exceptions import RunNotFound
from druks.core.utils.time import operator_local_day
from druks.durable.enums import RunState
from druks.durable.exceptions import AgentCallNotFound
from druks.durable.models import AgentCall, Artifact, Run
from druks.durable.reads import read_ask, read_slice
from druks.durable.schemas import AgentCallResponse
from druks.harnesses.providers import Provider, get_providers
from druks.manifests.questions import Question
from druks.mcp.gateway import exceptions, schemas
from druks.notifications.exceptions import AnswerNotAllowedError, InvalidChoiceError
from druks.notifications.services import check_answerer, validate_in_app_answer
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.settings import get_settings
from druks.usage.models import UsageScrape
from druks.usage.reads import list_finished_calls, list_finished_turns
from druks.usage.schemas import UsageHistoryPoint
from druks.usage.trends import FIVE_HOUR_RANGE, WEEK_RANGE, downsample

_TRANSCRIPT_TAIL_BYTES = 8 * 1024
_STDERR_TAIL_BYTES = 4 * 1024
_ARTIFACT_CHUNK_BYTES = 4 * 1024
_HISTORY_POINTS = 8


async def get_gate(session: AsyncSession, run_id: str) -> schemas.GateResponse:
    run = await session.get(Run, run_id)
    if not run:
        raise RunNotFound(run_id)
    if run.state != RunState.PARKED.value:
        raise exceptions.GateNotOpen(run_id, run.failure if run.is_replaced else "")
    ask = await read_ask(session, run)
    # Run.get_ask gives an in-app ask its document, or none. Each other ask names none,
    # so the gate shows the last document of the run.
    if ask.get("presentation") != "in_app":
        artifact = await Artifact.get_latest_for_run(session, run.id)
    elif ask["artifact_id"]:
        artifact = await session.get(Artifact, ask["artifact_id"])
    else:
        artifact = None
    waiting_for = None
    if account_id := current_account_id.get():
        try:
            await check_answerer(session, run, account_id)
        except AnswerNotAllowedError:
            waiting_for = ask.get("approver") or run.account.username
    return schemas.GateResponse(
        workflow=await run.get_label(),
        expires_at=run.input_expires_at,
        waiting_for=waiting_for,
        run=run.id,
        gate=run.input_gate,  # type: ignore[arg-type]
        parked_at=run.input_requested_at,  # type: ignore[arg-type]
        ask=(await Question.read(session, run, ask)).get_ask(),
        artifact=await _artifact_content(session, artifact),
    )


async def answer_gate(
    session: AsyncSession,
    run_id: str,
    account_id: str | None,
    *,
    parked_at: datetime,
    control: str,
    answers: dict[str, str],
    edits: dict[str, str],
    note: str,
) -> schemas.GateAnswerResponse:
    # Read past the identity map: the receipt/park comparison must see the row as it is.
    run = await session.get(Run, run_id, populate_existing=True)
    if not run:
        raise RunNotFound(run_id)
    already_answered = schemas.GateAnswerResponse(
        run=run.id,
        parked_at=parked_at,
        result="already_answered",
        message="This question has an answer already.",
    )
    if run.answer_parked_at == parked_at:
        return already_answered
    if run.state != RunState.PARKED.value:
        raise exceptions.GateNotOpen(run_id, run.failure if run.is_replaced else "")
    if run.input_requested_at != parked_at:
        raise exceptions.GateRoundStale(run_id)
    ask = run.input_request
    if not ask or ask.get("presentation") != "in_app":
        raise exceptions.GateNotAnswerable(run_id)
    try:
        payload = await validate_in_app_answer(
            session,
            run,
            account_id=account_id,
            control=control,
            answers=answers,
            edits=edits,
            note=note,
        )
    except AnswerNotAllowedError as error:
        raise exceptions.GateAnswerNotAllowed(str(error)) from error
    except InvalidChoiceError as error:
        raise exceptions.InvalidGateAnswer(str(error)) from error
    message = await _get_answer_message(run, payload)
    if await run.resume(**payload):
        return schemas.GateAnswerResponse(
            run=run.id, parked_at=parked_at, result="answered", message=message
        )
    # Another answer can take the round before the run records its receipt.
    return already_answered


async def _get_answer_message(run: Run, reply: dict) -> str:
    """The sentence that a person reads after ``reply``, the answer to the question that
    ``run`` waits on. It names the subject of the run in bold, or the workflow of a run
    with no subject."""
    # A person can rename the row while the question is open.
    subject = await run.get_subject()
    row = subject and await (await run.load_workflow()).subject.get_or_none(id=subject["id"])
    name = row.key if row else await run.get_label()
    control = reply["action"]
    if control == "request_changes":
        return f"Changes requested for **{name}**."
    # A review of a Python app approves with its own control.
    if run.input_request.get("approves") or control == "approve":
        if control == "stop":
            return f"**{name}** rejected."
        if changed_fields := reply.get("changed_fields"):
            labels = ", ".join(changed_fields.values())
            return (
                f"The approval of **{name}** is not valid: {labels} changed while the "
                "question was open."
            )
        return f"**{name}** approved."
    return f"Answer sent for **{name}**."


async def get_agent_call(session: AsyncSession, call_id: str) -> schemas.AgentCallDetailResponse:
    call = await AgentCall.get(session, call_id)
    layout = call.artifact_layout
    return schemas.AgentCallDetailResponse(
        run=call.run_id,
        call=AgentCallResponse.model_validate(call),
        transcript=read_slice(
            layout.transcript, offset=-_TRANSCRIPT_TAIL_BYTES, limit=_TRANSCRIPT_TAIL_BYTES
        ).text,
        stderr=read_slice(layout.stderr, offset=-_STDERR_TAIL_BYTES, limit=_STDERR_TAIL_BYTES).text,
        artifact=await _artifact_content(session, await Artifact.get_for_call(session, call.id)),
    )


async def _artifact_content(
    session: AsyncSession, artifact: Artifact | None
) -> schemas.ArtifactContent | None:
    if not artifact:
        return
    try:
        call = await AgentCall.get(session, artifact.agent_call_id)
    except AgentCallNotFound:
        return
    path = call.get_file_path(artifact.path)
    if not path:
        return
    return schemas.ArtifactContent(
        call_id=artifact.agent_call_id,
        kind=artifact.kind,
        title=artifact.title,
        content=read_slice(path, offset=0, limit=_ARTIFACT_CHUNK_BYTES).text,
    )


async def get_usage(session: AsyncSession, account: Account) -> schemas.AgentUsageResponse:
    now = datetime.now(UTC)
    timezone, local_start = operator_local_day(get_settings().timezone, now)
    until = local_start + timedelta(days=1)
    calls = await list_finished_calls(session, account.id, since=local_start, until=until)
    turns = await list_finished_turns(session, account.id, since=local_start, until=until)
    spend = 0.0
    tokens = 0
    for _, cost_usd, row_tokens, _ in [*calls, *turns]:
        if cost_usd:
            spend += float(cost_usd)
        tokens += row_tokens
    return schemas.AgentUsageResponse(
        day=local_start.date().isoformat(),
        timezone=str(timezone),
        spend_today_usd=round(spend, 4),
        tokens_today=tokens,
        runs_today=len(calls),
        providers=[
            await _provider_usage(session, provider, account.id, now=now)
            for provider in get_providers()
        ],
    )


async def _provider_usage(
    session: AsyncSession, provider: Provider, account_id: str, *, now: datetime
) -> schemas.AgentProviderUsage:
    subscription = await VaultSecret.lookup(
        session, SecretKind.SUBSCRIPTION, Audience.provider(provider.id), account_id
    )
    row = None
    # The readings of a login stay after it, and a pasted token has none.
    if subscription and provider.has_usage(subscription):
        row = await UsageScrape.latest_for(session, provider.id, account_id)
    if not row:
        return schemas.AgentProviderUsage(id=provider.id, is_connected=bool(subscription))
    history = await UsageScrape.history_for(
        session, provider.id, account_id, since=now - WEEK_RANGE
    )
    five_hour_cutoff = now - FIVE_HOUR_RANGE
    five_hour = [
        UsageHistoryPoint(t=point.scraped_at, pct=point.five_hour_percent_left)
        for point in history
        # ast-grep-ignore: rule-2 -- Zero percent left is a sample; None means no reading.
        if point.five_hour_percent_left is not None and point.scraped_at >= five_hour_cutoff
    ]
    week = [
        UsageHistoryPoint(t=point.scraped_at, pct=binding["percent_left"])
        for point in history
        if (binding := point.binding_week())
    ]
    binding_week = row.binding_week() or {}
    return schemas.AgentProviderUsage(
        id=provider.id,
        is_connected=True,
        plan_tier=row.plan_tier,
        five_hour_percent_left=row.five_hour_percent_left,
        five_hour_resets_at=row.five_hour_resets_at,
        week_percent_left=binding_week.get("percent_left"),
        week_resets_at=binding_week.get("resets_at"),
        main_limit_reached=row.main_limit_reached,
        is_unlimited=row.unlimited,
        scraped_at=row.scraped_at,
        five_hour_history=downsample(five_hour, cap=_HISTORY_POINTS),
        week_history=downsample(week, cap=_HISTORY_POINTS),
    )
