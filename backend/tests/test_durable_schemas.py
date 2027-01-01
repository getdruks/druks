from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.durable.enums import RunState
from druks.durable.exceptions import GateTimeout
from druks.durable.models import AgentCall, Run
from druks.durable.reads import _status
from druks.durable.schemas import RunResponse
from druks.models import Base
from druks_field_notes.workflows import Summarize


def _run(
    id: str,
    kind: str,
    state: RunState,
    input_gate: str | None = None,
    failure: str | None = None,
    failure_code: str | None = None,
    agent_calls: list[AgentCall] | None = None,
) -> Run:
    return Run(
        id=id,
        kind=kind,
        state=state.value,
        input_gate=input_gate,
        failure=failure,
        failure_code=failure_code,
        account=Account(username="op@example.com"),
        agent_calls=agent_calls or [],
    )


async def test_status_carries_the_latest_agent_call_agent(druks_db):
    run = _run(
        "new",
        "software_factory.build",
        RunState.RUNNING,
        agent_calls=[AgentCall(agent="generate_plan"), AgentCall(agent="implement")],
    )
    catalog = await Catalog.current(druks_db)
    assert _status(run, set(), catalog).agent == "implement"


async def test_parked_status_carries_no_agent_even_when_the_run_has_calls(druks_db):
    # A parked run keeps its calls. The status never reads them. The fact stays
    # consistent with the board, where a parked row never queries them.
    run = _run(
        "new",
        "software_factory.build",
        RunState.PARKED,
        "review",
        agent_calls=[AgentCall(agent="implement")],
    )
    status = _status(run, set(), await Catalog.current(druks_db))
    assert not status.agent
    assert status.gate == "review"


async def test_status_carries_the_gate_timeout_reason(druks_db):
    # The gate timeout's stamped failure_code rides the status as ``reason``. The
    # board renders the re-trigger hint from it instead of a bare "failed".
    run = _run("new", Summarize.kind, RunState.FAILED, failure_code=GateTimeout.code)
    status = _status(run, set(), await Catalog.current(druks_db))
    assert status.reason == GateTimeout.code
    assert status.kind == Summarize.kind


async def test_status_carries_failure_but_no_reason_when_the_run_crashed(druks_db):
    run = _run("new", Summarize.kind, RunState.FAILED, failure="boom")
    status = _status(run, set(), await Catalog.current(druks_db))
    assert not status.reason
    assert status.failure == "boom"


async def test_a_run_response_carries_an_orphaned_run(druks_db):
    # Every state a run derives projects onto a run response, orphaned included.
    run = _run("gone", Summarize.kind, RunState.ORPHANED)
    run.created_at = run.updated_at = Base.utc_now()
    workflow = (await Catalog.current(druks_db)).workflows[run.kind]
    assert RunResponse.from_run(run, workflow).state == RunState.ORPHANED
