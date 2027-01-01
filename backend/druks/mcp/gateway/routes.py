from typing import Annotated

from fastapi import APIRouter, Depends, Path

from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account, is_from_person
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.exceptions import RunNotFound, agent_error_responses
from druks.mcp.gateway import exceptions as gate_errors
from druks.mcp.gateway import schemas, services
from druks.teams.dependencies import require_call_access, require_run_access

# The docstrings here are the derived tool descriptions. operation_id is the tool name.
# A rename of either one is a break, never a side effect of a refactor.
router = APIRouter(prefix="/api", tags=["agent"])


@router.get(
    "/gates/{run}",
    operation_id="get_gate",
    dependencies=[Depends(require_run_access)],
    response_model=schemas.GateResponse,
    response_model_by_alias=True,
    responses=agent_error_responses(
        RunNotFound("run-123"),
        gate_errors.GateNotOpen("run-123"),
    ),
)
async def get_gate(
    session: SessionDep,
    run: Annotated[str, Path(description="The parked run, from list_open_subjects.")],
) -> schemas.GateResponse:
    """A parked run's open gate: the ask, a bounded artifact chunk, and
    parkedAt. Echo parkedAt unchanged to answer_gate. ask.presentation is
    in_app when answer_gate takes this gate. A person answers an external ask at
    ask.url. ask.label says what it waits for. Do not call answer_gate on it. Report
    where a person answers it instead. An ask with allows gives the workflow a
    permission, and answer_gate refuses it. Only the person answers it, on the run's page
    in Druks. Tell the person to answer it there."""
    return await services.get_gate(session, run)


@router.post(
    "/gates/{run}/answer",
    operation_id="answer_gate",
    dependencies=[Depends(require_run_access)],
    openapi_extra={"x-destructive": False, "x-idempotent": True},
    response_model=schemas.GateAnswerResponse,
    response_model_by_alias=True,
    responses=agent_error_responses(
        gate_errors.InvalidGateAnswer(
            "The ask offers no control 'merge'. Answer with a control that it offers."
        ),
        gate_errors.GateAnswerNotAllowed(
            "Only the admin of the number that started this run can answer it. Ask that admin "
            "to answer it."
        ),
        RunNotFound("run-123"),
        gate_errors.GateRoundStale("run-123"),
        gate_errors.GateNotOpen("run-123"),
        gate_errors.GateNotAnswerable("run-123"),
    ),
)
async def answer_gate(
    session: SessionDep,
    run: Annotated[str, Path(description="The parked run from get_gate.")],
    body: schemas.AnswerGateRequest,
    is_from_person: Annotated[bool, Depends(is_from_person)],
) -> schemas.GateAnswerResponse:
    """Answer the gate that get_gate showed, and resume the run. parkedAt must echo
    get_gate's value unchanged. A second answer to the same parkedAt reports
    already_answered. request_changes needs a note when its control in get_gate's ask has
    note_required. answer_gate refuses an ask with allows. Only the person answers it, on
    the run's page in Druks."""
    return await services.answer_gate(
        session,
        run,
        current_account_id.get(),
        is_from_person=is_from_person,
        parked_at=body.parked_at,
        control=body.control,
        answers=body.answers,
        edits=body.edits,
        note=body.note,
    )


@router.get(
    "/agent-calls/{call}",
    operation_id="get_agent_call",
    dependencies=[Depends(require_call_access)],
    response_model=schemas.AgentCallDetailResponse,
    response_model_by_alias=True,
    responses=agent_error_responses(gate_errors.AgentCallNotFound("call-123")),
)
async def get_agent_call(
    session: SessionDep,
    call: Annotated[str, Path(description="An agent call, latestAgentCall in list_open_subjects.")],
) -> schemas.AgentCallDetailResponse:
    """One agent call's metadata with bounded transcript and stderr tails and
    an artifact chunk."""
    return await services.get_agent_call(session, call)


@router.get(
    "/usage/summary",
    operation_id="get_usage",
    response_model=schemas.AgentUsageResponse,
    response_model_by_alias=True,
)
async def get_usage(
    session: SessionDep, account: Account = Depends(current_account)
) -> schemas.AgentUsageResponse:
    """The caller's harness quota snapshot and today's spend. It is a pure read and
    never triggers a scrape."""
    return await services.get_usage(session, account)
