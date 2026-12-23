from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jsonschema
import pytest
from drukbox_sdk import DeletedSandboxHost
from drukbox_sdk.exceptions import SandboxUnavailableError
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.chat.models import Conversation
from druks.durable.dbos_state import workflow_status
from druks.harnesses.artifacts import persist_prompt
from druks.models import Base
from druks.sandbox.constants import MACHINE_LABEL, RUN_LABEL
from druks.settings import get_settings
from druks.testing import seed_call, seed_run
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize
from sqlalchemy import event, update

# A copy of the schema that the route's reader validates with. The reader refuses the whole
# read when one row breaks it.
TIME = {
    "type": "string",
    "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$",
}
COST = {"type": "string", "pattern": r"^[0-9]+(?:\.[0-9]{1,4})?$"}
NAME = {"type": "string", "minLength": 1}
TOKENS = {
    "type": ["object", "null"],
    "required": ["input", "cachedInput", "cacheCreation", "output", "reasoning"],
    "additionalProperties": False,
    "properties": {
        name: {"type": "integer", "minimum": 0}
        for name in ["input", "cachedInput", "cacheCreation", "output", "reasoning"]
    },
}


def _rows_schema(properties: dict) -> dict:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "required": list(properties),
            "additionalProperties": False,
            "properties": properties,
        },
    }


USAGE_SCHEMA = {
    "type": "object",
    "required": ["calls", "turns", "boxes"],
    "additionalProperties": False,
    "properties": {
        "calls": _rows_schema(
            {
                "id": NAME,
                "harness": {"type": ["string", "null"]},
                "model": NAME,
                "agent": NAME,
                "workflow": NAME,
                "status": NAME,
                "startedAt": TIME,
                "endedAt": TIME,
                "tokens": TOKENS,
                "costUsd": {**COST, "type": ["string", "null"]},
            }
        ),
        "turns": _rows_schema(
            {
                "id": NAME,
                "harness": {"type": ["string", "null"]},
                "model": {"type": ["string", "null"]},
                "startedAt": TIME,
                "endedAt": TIME,
                "tokens": TOKENS,
                "costUsd": COST,
            }
        ),
        "boxes": _rows_schema(
            {
                "id": NAME,
                "machine": {"type": ["string", "null"]},
                "provider": NAME,
                "instanceType": {"type": ["string", "null"]},
                "cpu": {"type": ["integer", "null"], "minimum": 1},
                "memoryGb": {"type": ["integer", "null"], "minimum": 1},
                "hasRun": {"type": "boolean"},
                "startedAt": TIME,
                "endedAt": TIME,
            }
        ),
    },
}


def _time(at) -> str:
    return at.isoformat().replace("+00:00", "Z")


def _deleted_host(host_id, *, started_at, ended_at, run_id="", machine="", **fields):
    """A host that Drukbox deleted, as Druks labelled it when it asked for it."""
    host = {
        "id": host_id,
        "service_account": "druks",
        "provider": "hetzner",
        "labels": {MACHINE_LABEL: machine, RUN_LABEL: run_id},
        "instance_type": None,
        "cpu": None,
        "memory_gb": None,
        "created_at": started_at.isoformat(),
        "activated_at": started_at.isoformat(),
        "claimed_at": None,
        "deleted_at": ended_at.isoformat(),
    }
    return DeletedSandboxHost(**host | fields)


@pytest.fixture
def drukbox(monkeypatch) -> SimpleNamespace:
    """A Drukbox that answers the hosts in ``hosts`` that it deleted in the window."""
    hosts = []

    async def list_deleted_hosts(*, since, until):
        return [host for host in hosts if since <= datetime.fromisoformat(host.deleted_at) < until]

    api = SimpleNamespace(hosts=hosts, list_deleted_hosts=list_deleted_hosts, aclose=AsyncMock())
    monkeypatch.setattr(get_settings().sandbox, "service_url", "http://drukbox")
    monkeypatch.setattr("druks.sandbox.client.Client._api", lambda self: api)
    return api


async def _seed_ended_run(druks_db, *, created_at, ended_at):
    run = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    run.created_at = created_at
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == run.id)
        .values(updated_at=int(ended_at.timestamp() * 1000))
    )
    return run


async def _seed_turn(druks_db, conversation, *, delivered_at, finished_at):
    turn = await conversation.create_message(druks_db, "How much?")
    turn.delivered_at, turn.turn_finished_at = delivered_at, finished_at
    return turn


async def test_installation_usage_lists_what_ended_since(druks_db, druks_client, drukbox):
    now = Base.utc_now()
    since = now - timedelta(hours=1)
    before = since - timedelta(minutes=5)
    note = await Note.create(body="the secret subject of the run")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note)
    ended_run = await _seed_ended_run(
        druks_db, created_at=now - timedelta(minutes=50), ended_at=now - timedelta(minutes=20)
    )
    old_run = await _seed_ended_run(druks_db, created_at=before, ended_at=before)
    run_ended_at_since = await _seed_ended_run(druks_db, created_at=since, ended_at=since)

    finished = await seed_call(druks_db, run, "field_notes.write_gist", model="anthropic/opus")
    finished.harness = "claude"
    finished.started_at = now - timedelta(minutes=10)
    finished.finished_at = now - timedelta(minutes=2)
    finished.cost_usd = 0.123456
    finished.cost_metadata = {
        "provider": "anthropic",
        "input_tokens": 10,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 30,
        "output_tokens": 40,
    }
    persist_prompt(Path(finished.artifact_dir), call_id=finished.id, prompt="the secret prompt")
    recovered = await seed_call(druks_db, run, "field_notes.summarize", status="abandoned")
    recovered.finished_at = since
    left_running = await seed_call(druks_db, ended_run, "field_notes.summarize", status="running")
    left_running.started_at = now - timedelta(minutes=40)
    left_at_since = await seed_call(
        druks_db, run_ended_at_since, "field_notes.summarize", status="running"
    )
    old_finished = await seed_call(druks_db, run, "field_notes.summarize")
    old_finished.finished_at = before
    await seed_call(druks_db, old_run, "field_notes.summarize", status="running")
    await seed_call(druks_db, run, "field_notes.summarize", status="running")

    conversation = await Conversation.create(druks_db, account_id=run.account_id, body="Hi")
    turn = await _seed_turn(
        druks_db,
        conversation,
        delivered_at=now - timedelta(minutes=3),
        finished_at=now - timedelta(minutes=1),
    )
    turn.harness, turn.model = "claude", "anthropic/opus"
    turn.token_usage = {
        "input_tokens": 5,
        "output_tokens": 6,
        "cached_input_tokens": 1,
        "cache_creation_tokens": 2,
        "reasoning_tokens": 3,
        "total_tokens": 11,
    }
    turn.cost_usd = 0.01
    long_turn = await _seed_turn(druks_db, conversation, delivered_at=before, finished_at=since)
    await _seed_turn(druks_db, conversation, delivered_at=before, finished_at=before)
    await _seed_turn(druks_db, conversation, delivered_at=now, finished_at=None)

    claimed_at = now - timedelta(minutes=30)
    drukbox.hosts.extend(
        [
            _deleted_host(
                "released",
                run_id=run.id,
                machine="large",
                instance_type="cx42",
                started_at=now - timedelta(minutes=20),
                ended_at=now - timedelta(minutes=1),
            ),
            # Its label names a run that is gone.
            _deleted_host(
                "expired",
                run_id="a-deleted-run",
                cpu=4,
                memory_gb=8,
                started_at=now - timedelta(hours=2),
                ended_at=since,
            ),
            _deleted_host(
                "warm",
                started_at=now - timedelta(hours=3),
                claimed_at=claimed_at.isoformat(),
                ended_at=now - timedelta(minutes=5),
            ),
            _deleted_host("ended_before", started_at=before - timedelta(hours=1), ended_at=before),
            # Druks got no box: Drukbox did not finish this one.
            _deleted_host("never_active", started_at=before, ended_at=now, activated_at=None),
            # A host that another caller of the same Drukbox made.
            _deleted_host("not_druks", started_at=before, ended_at=now, labels={}),
        ]
    )
    await druks_db.flush()

    response = await druks_client.get(
        "/api/usage/installation", params={"since": since.isoformat()}
    )

    assert response.status_code == 200
    body = response.json()
    jsonschema.validate(body, USAGE_SCHEMA)
    calls = {call["id"]: call for call in body["calls"]}
    assert set(calls) == {finished.id, recovered.id, left_running.id, left_at_since.id}
    assert calls[finished.id] == {
        "id": finished.id,
        "harness": "claude",
        "model": "anthropic/opus",
        "agent": "field_notes.write_gist",
        "workflow": Summarize.kind,
        "status": "succeeded",
        "startedAt": _time(finished.started_at),
        "endedAt": _time(finished.finished_at),
        "tokens": {
            "input": 60,
            "cachedInput": 20,
            "cacheCreation": 30,
            "output": 40,
            "reasoning": 0,
        },
        "costUsd": "0.1235",
    }
    assert calls[recovered.id]["status"] == "abandoned"
    assert calls[recovered.id]["endedAt"] == _time(since)
    left = calls[left_running.id]
    await druks_db.refresh(ended_run, ["updated_at"])
    assert (left["status"], left["endedAt"], left["costUsd"]) == (
        "abandoned",
        _time(ended_run.updated_at),
        None,
    )
    assert left["tokens"] is None
    turns = {turn["id"]: turn for turn in body["turns"]}
    assert set(turns) == {turn.id, long_turn.id}
    assert turns[turn.id] == {
        "id": turn.id,
        "harness": "claude",
        "model": "anthropic/opus",
        "startedAt": _time(turn.delivered_at),
        "endedAt": _time(turn.turn_finished_at),
        "tokens": {"input": 5, "cachedInput": 1, "cacheCreation": 2, "output": 6, "reasoning": 3},
        "costUsd": "0.0100",
    }
    boxes = {box["id"]: box for box in body["boxes"]}
    assert set(boxes) == {"released", "expired", "warm"}
    assert boxes["released"] == {
        "id": "released",
        "machine": "large",
        "provider": "hetzner",
        "instanceType": "cx42",
        "cpu": None,
        "memoryGb": None,
        "hasRun": True,
        "startedAt": _time(now - timedelta(minutes=20)),
        "endedAt": _time(now - timedelta(minutes=1)),
    }
    assert (boxes["expired"]["cpu"], boxes["expired"]["memoryGb"]) == (4, 8)
    assert boxes["expired"]["hasRun"] is False
    assert boxes["expired"]["endedAt"] == _time(since)
    # A warm box counts from when Druks got it.
    assert boxes["warm"]["startedAt"] == _time(claimed_at)
    assert "the secret prompt" not in response.text
    assert run.subject_key not in response.text
    assert note.body not in response.text


async def test_installation_usage_lists_what_ended_before_until(druks_db, druks_client, drukbox):
    now = Base.utc_now()
    since = now - timedelta(hours=1)
    until = now - timedelta(minutes=10)
    run = await seed_run(druks_db, kind=Summarize.kind)
    conversation = await Conversation.create(druks_db, account_id=run.account_id, body="Hi")
    rows = {}
    for name, at in (
        ("just_before", until - timedelta(seconds=1)),
        ("at_until", until),
        ("in_the_future", now + timedelta(hours=1)),
    ):
        call = await seed_call(druks_db, run, "field_notes.summarize")
        call.finished_at = at
        ended_run = await _seed_ended_run(druks_db, created_at=at, ended_at=at)
        left_running = await seed_call(
            druks_db, ended_run, "field_notes.summarize", status="running"
        )
        turn = await _seed_turn(druks_db, conversation, delivered_at=at, finished_at=at)
        drukbox.hosts.append(
            _deleted_host(f"box_{name}", started_at=at - timedelta(minutes=5), ended_at=at)
        )
        rows[name] = ({call.id, left_running.id}, [turn.id], [f"box_{name}"])
    await druks_db.flush()

    async def read(until) -> tuple[set, list, list]:
        response = await druks_client.get(
            "/api/usage/installation",
            params={"since": since.isoformat(), "until": until.isoformat()},
        )
        assert response.status_code == 200
        body = response.json()
        return (
            {call["id"] for call in body["calls"]},
            [turn["id"] for turn in body["turns"]],
            [box["id"] for box in body["boxes"]],
        )

    assert await read(until) == rows["just_before"]
    calls, turns, boxes = await read(now + timedelta(days=1))
    assert calls == rows["just_before"][0] | rows["at_until"][0]
    assert turns == rows["just_before"][1] + rows["at_until"][1]
    assert boxes == ["box_just_before", "box_at_until"]


async def test_installation_usage_fails_when_drukbox_does_not_list_the_boxes(
    druks_db, druks_client, drukbox
):
    """An answer without the boxes would read as a window with none."""
    drukbox.list_deleted_hosts = AsyncMock(side_effect=SandboxUnavailableError("no route"))

    response = await druks_client.get(
        "/api/usage/installation", params={"since": Base.utc_now().isoformat()}
    )

    assert response.status_code == 502


async def test_installation_usage_loads_no_secret_and_no_account_of_a_call(druks_db, druks_client):
    run = await seed_run(druks_db, kind=Summarize.kind)
    await seed_call(druks_db, run, "field_notes.summarize")
    druks_db.expunge_all()
    statements = []

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    connection = druks_db.bind.sync_connection
    event.listen(connection, "before_cursor_execute", record)
    try:
        response = await druks_client.get(
            "/api/usage/installation",
            params={"since": (Base.utc_now() - timedelta(hours=1)).isoformat()},
        )
    finally:
        event.remove(connection, "before_cursor_execute", record)

    assert response.status_code == 200
    assert len(response.json()["calls"]) == 1
    [calls_read] = [statement for statement in statements if "agent_calls" in statement]
    assert "vault" not in calls_read
    assert "accounts" not in calls_read
    assert "agent_calls.last_error" not in calls_read
    assert not [statement for statement in statements if "vault" in statement]


async def test_installation_usage_refuses_a_member(druks_db, druks_client):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    admin.role = Role.ADMIN
    member = await Account.get_or_create(druks_db, "op@example.com")
    member.role = Role.MEMBER
    await druks_db.flush()

    response = await druks_client.get(
        "/api/usage/installation", params={"since": Base.utc_now().isoformat()}
    )

    assert response.status_code == 403
