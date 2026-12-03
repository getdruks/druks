from druks.durable.enums import RunState
from druks.durable.models import AgentCall, Run


def _run(failure=None, state=RunState.FAILED.value, agent_calls=()):
    return Run(failure=failure, state=state, agent_calls=list(agent_calls))


def test_explicit_failure_wins():
    assert _run(failure="gate timed out").failure_message == "gate timed out"


def test_crash_falls_back_to_terminal_call_error():
    run = _run(agent_calls=[AgentCall(last_error="boom in step two")])
    assert run.failure_message == "boom in step two"


def test_running_run_stays_none():
    assert not _run(state=RunState.RUNNING.value).failure_message


def test_failed_without_calls_stays_none():
    assert not _run().failure_message
