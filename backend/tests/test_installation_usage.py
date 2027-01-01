import json
import sys
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import druks.settings
import pytest
from drukbox_sdk import DeletedSandboxHost
from drukbox_sdk.exceptions import SandboxAuthError, SandboxUnavailableError
from druks import cli
from druks.chat.models import Conversation
from druks.durable.dbos_state import workflow_status
from druks.models import Base
from druks.sandbox.constants import MACHINE_LABEL
from druks.settings import get_settings
from druks.testing import seed_call, seed_run
from druks_field_notes.workflows import Summarize
from sqlalchemy import event, update


def _at(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), UTC)


def _deleted_host(host_id, *, started_at, ended_at, machine="", **fields):
    """A host that Drukbox deleted, as Druks labelled it when it asked for it."""
    host = {
        "id": host_id,
        "service_account": "druks",
        "provider": "hetzner",
        "labels": {MACHINE_LABEL: machine},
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


async def _seed_turn(druks_db, conversation, *, delivered_at, finished_at):
    turn = await conversation.create_message(druks_db, "How much?")
    turn.delivered_at, turn.turn_finished_at = delivered_at, finished_at
    return turn


async def test_installation_usage_totals_what_ended_on_each_day(druks_db, druks_client, drukbox):
    today = Base.utc_now().date()
    first, second = today - timedelta(days=2), today - timedelta(days=1)
    empty = first - timedelta(days=1)
    run = await seed_run(druks_db, kind=Summarize.kind)
    ended_run = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    ended_run.created_at = _at(second, 9)
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == ended_run.id)
        .values(updated_at=int(_at(second, 10).timestamp() * 1000))
    )

    finished = await seed_call(druks_db, run, "field_notes.write_gist", model="anthropic/opus")
    finished.harness = "claude"
    finished.finished_at = _at(first, 12)
    finished.cost_usd = 0.123456
    finished.cost_metadata = {
        "provider": "anthropic",
        "input_tokens": 10,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 30,
        "output_tokens": 40,
    }
    tokenless = await seed_call(druks_db, run, "field_notes.write_gist", model="anthropic/opus")
    tokenless.harness = "claude"
    tokenless.finished_at = _at(first, 13)
    tokenless.cost_usd = 0.1
    # Druks prices a Codex call, and stores no cost for a model with no price.
    unpriced = await seed_call(druks_db, run, "field_notes.write_gist", model="openai/unlisted")
    unpriced.harness = "codex"
    unpriced.finished_at = _at(first, 15)
    free = await seed_call(druks_db, run, "field_notes.write_gist", model="anthropic/opus")
    free.harness = "claude"
    free.finished_at = _at(first, 16)
    free.cost_usd = 0.0
    recovered = await seed_call(druks_db, run, "field_notes.summarize", status="abandoned")
    recovered.finished_at = _at(first, 14)
    await seed_call(druks_db, ended_run, "field_notes.summarize", status="running")
    before = await seed_call(druks_db, run, "field_notes.summarize")
    before.finished_at = _at(empty, 0) - timedelta(seconds=1)
    after = await seed_call(druks_db, run, "field_notes.summarize")
    after.finished_at = _at(today, 0)
    await seed_call(druks_db, run, "field_notes.summarize", status="running")

    conversation = await Conversation.create(druks_db, account_id=run.account_id, body="Hi")
    for finished_at, cost_usd, tokens in (
        (
            _at(second, 8),
            0.01,
            {
                "input_tokens": 5,
                "output_tokens": 6,
                "cached_input_tokens": 1,
                "cache_creation_tokens": 2,
                "reasoning_tokens": 3,
                "total_tokens": 11,
            },
        ),
        (_at(second, 9), 0.02, None),
    ):
        turn = await _seed_turn(
            druks_db,
            conversation,
            delivered_at=finished_at - timedelta(minutes=1),
            finished_at=finished_at,
        )
        turn.harness, turn.model = "claude", "anthropic/opus"
        turn.token_usage, turn.cost_usd = tokens, cost_usd
    await _seed_turn(druks_db, conversation, delivered_at=_at(second, 10), finished_at=None)
    for outside in (_at(empty, 0) - timedelta(seconds=1), _at(today, 0)):
        await _seed_turn(druks_db, conversation, delivered_at=outside, finished_at=outside)

    drukbox.hosts.extend(
        [
            _deleted_host(
                "released",
                machine="large",
                started_at=_at(first, 10),
                ended_at=_at(first, 10, 20),
            ),
            _deleted_host(
                "warm",
                started_at=_at(first, 8),
                claimed_at=_at(first, 11).isoformat(),
                ended_at=_at(first, 11, 30),
            ),
            # A browser box names only its provider.
            _deleted_host(
                "browser",
                provider="docker",
                started_at=_at(first, 15),
                ended_at=_at(first, 15, 5),
            ),
            # It ran over midnight and counts on the day it ended.
            _deleted_host(
                "overnight",
                machine="large",
                started_at=_at(first, 23),
                ended_at=_at(second, 1),
            ),
            _deleted_host(
                "ended_before",
                started_at=_at(empty, 0) - timedelta(hours=1),
                ended_at=_at(empty, 0) - timedelta(seconds=1),
            ),
            # Druks got no box: Drukbox did not finish this one.
            _deleted_host(
                "never_active", started_at=_at(first, 1), ended_at=_at(first, 2), activated_at=None
            ),
            # A host that another caller of the same Drukbox made.
            _deleted_host("not_druks", started_at=_at(first, 1), ended_at=_at(first, 2), labels={}),
        ]
    )
    await druks_db.flush()

    response = await druks_client.get(
        "/api/apps/usage/installation",
        params={"since": empty.isoformat(), "until": second.isoformat()},
    )

    assert response.status_code == 200
    tokens = {"input": 0, "cachedInput": 0, "cacheCreation": 0, "output": 0, "reasoning": 0}
    assert response.json() == {
        "days": [
            {"day": empty.isoformat(), "sandboxMinutes": [], "calls": [], "turns": []},
            {
                "day": first.isoformat(),
                "sandboxMinutes": [
                    {"provider": "docker", "machine": "", "minutes": 5.0},
                    {"provider": "hetzner", "machine": "", "minutes": 30.0},
                    {"provider": "hetzner", "machine": "large", "minutes": 20.0},
                ],
                "calls": [
                    {
                        "harness": None,
                        "model": "gpt-5.5",
                        "count": 1,
                        "costUsd": "0.0000",
                        "tokens": tokens,
                        "abandoned": 1,
                        "costUnknown": 1,
                    },
                    {
                        "harness": "claude",
                        "model": "anthropic/opus",
                        "count": 3,
                        "costUsd": "0.2235",
                        "tokens": {
                            "input": 60,
                            "cachedInput": 20,
                            "cacheCreation": 30,
                            "output": 40,
                            "reasoning": 0,
                        },
                        "abandoned": 0,
                        "costUnknown": 0,
                    },
                    {
                        "harness": "codex",
                        "model": "openai/unlisted",
                        "count": 1,
                        "costUsd": "0.0000",
                        "tokens": tokens,
                        "abandoned": 0,
                        "costUnknown": 1,
                    },
                ],
                "turns": [],
            },
            {
                "day": second.isoformat(),
                "sandboxMinutes": [{"provider": "hetzner", "machine": "large", "minutes": 120.0}],
                "calls": [
                    {
                        "harness": None,
                        "model": "gpt-5.5",
                        "count": 1,
                        "costUsd": "0.0000",
                        "tokens": tokens,
                        "abandoned": 1,
                        "costUnknown": 1,
                    }
                ],
                "turns": [
                    {
                        "harness": "claude",
                        "model": "anthropic/opus",
                        "count": 2,
                        "costUsd": "0.0300",
                        "tokens": {
                            "input": 5,
                            "cachedInput": 1,
                            "cacheCreation": 2,
                            "output": 6,
                            "reasoning": 3,
                        },
                    }
                ],
            },
        ]
    }


async def test_installation_usage_ends_at_today(druks_client, drukbox):
    today = Base.utc_now().date()

    async def read(since, until) -> list[str]:
        response = await druks_client.get(
            "/api/apps/usage/installation",
            params={"since": since.isoformat(), "until": until.isoformat()},
        )
        assert response.status_code == 200
        return [day["day"] for day in response.json()["days"]]

    assert await read(today - timedelta(days=1), today + timedelta(days=3)) == [
        (today - timedelta(days=1)).isoformat(),
        today.isoformat(),
    ]
    assert await read(today + timedelta(days=1), today + timedelta(days=3)) == []
    inverted = await druks_client.get(
        "/api/apps/usage/installation",
        params={"since": today.isoformat(), "until": (today - timedelta(days=1)).isoformat()},
    )
    assert inverted.status_code == 422


async def test_installation_usage_fails_when_drukbox_does_not_list_the_boxes(druks_client, drukbox):
    """An answer without the boxes would read as days with none."""
    drukbox.list_deleted_hosts = AsyncMock(side_effect=SandboxUnavailableError("no route"))

    response = await druks_client.get(
        "/api/apps/usage/installation", params={"since": Base.utc_now().date().isoformat()}
    )

    assert response.status_code == 502


@pytest.fixture
def command_settings(tmp_path, monkeypatch, registered_apps) -> None:
    """The settings that the command loads: the suite's, with a data folder of the test."""
    settings = get_settings().model_copy(update={"data_dir": tmp_path})
    monkeypatch.setattr(druks.settings, "load_settings", lambda: settings)


def test_the_usage_command_prints_the_totals_of_each_day_as_json(
    drukbox, command_settings, monkeypatch, capsys
):
    yesterday = Base.utc_now().date() - timedelta(days=1)
    drukbox.hosts.append(
        _deleted_host(
            "released",
            machine="large",
            started_at=_at(yesterday, 10),
            ended_at=_at(yesterday, 10, 20),
        )
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["druks", "usage", "--since", yesterday.isoformat(), "--until", yesterday.isoformat()],
    )

    cli.main()

    assert json.loads(capsys.readouterr().out) == {
        "days": [
            {
                "day": yesterday.isoformat(),
                "sandboxMinutes": [{"provider": "hetzner", "machine": "large", "minutes": 20.0}],
                "calls": [],
                "turns": [],
            }
        ]
    }


def test_the_usage_command_fails_when_drukbox_does_not_list_the_boxes(
    drukbox, command_settings, monkeypatch
):
    drukbox.list_deleted_hosts = AsyncMock(side_effect=SandboxAuthError("401 Unauthorized"))
    today = Base.utc_now().date().isoformat()
    monkeypatch.setattr(sys, "argv", ["druks", "usage", "--since", today, "--until", today])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    assert exited.value.code == (
        "druks usage: Drukbox did not list the deleted boxes: 401 Unauthorized. Check that Drukbox "
        "runs, that its build lists deleted boxes, and that it accepts the sandbox service "
        "token."
    )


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
            "/api/apps/usage/installation", params={"since": Base.utc_now().date().isoformat()}
        )
    finally:
        event.remove(connection, "before_cursor_execute", record)

    assert response.status_code == 200
    [today] = response.json()["days"]
    assert [entry["count"] for entry in today["calls"]] == [1]
    [calls_read] = [statement for statement in statements if "agent_calls" in statement]
    assert "vault" not in calls_read
    assert "accounts" not in calls_read
    assert "agent_calls.last_error" not in calls_read
    assert not [statement for statement in statements if "vault" in statement]
