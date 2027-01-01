import json
import os
import subprocess
import sys

import psycopg
import pytest
from dbos import DBOSClient, run_dbos_database_migrations
from druks.accounts.models import Account
from druks.chat.models import Conversation
from druks.database import session_scope
from druks.durable.dbos_state import DBOS_SYSTEM_SCHEMA
from druks.schedules.constants import RUN_SCHEDULE_WORKFLOW
from druks.schedules.models import Schedule
from druks.secrets.models import VaultSecret
from druks.testing import init_db, worker_name
from sqlalchemy import NullPool, create_engine
from sqlalchemy.ext.asyncio import create_async_engine

# The command is a process of its own, so it reads only what a commit made visible.

PG_BASE = os.environ.get("DRUKS_TEST_PG", "postgresql://druks:druks@localhost:5432")
DB = worker_name("druks_account_offboarding_durable_test")
URL = f"{PG_BASE.replace('postgresql://', 'postgresql+psycopg://')}/{DB}"


@pytest.fixture
async def engine():
    with psycopg.connect(f"{PG_BASE}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {DB}")
    schema_engine = create_engine(URL)
    init_db(schema_engine)
    schema_engine.dispose()
    run_dbos_database_migrations(system_database_url=URL, schema=DBOS_SYSTEM_SCHEMA)
    created = create_async_engine(URL, poolclass=NullPool)
    yield created
    await created.dispose()


def offboard(username: str, data_dir) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "druks.cli", "accounts", "offboard", username],
        env={**os.environ, "DRUKS_DATABASE_URL": URL, "DRUKS_DATA_DIR": str(data_dir)},
        cwd=data_dir,
        capture_output=True,
        text=True,
        timeout=60,
    )


async def test_the_command_ends_access_from_a_process_without_dbos(engine, tmp_path):
    slack = {"authority": "slack:T1", "subject": "U100"}
    async with session_scope(engine) as session:
        await Account.get_or_create(session, "owner@example.com")
        alice = await Account.get_or_create(session, "alice@example.com")
        await VaultSecret.connect(
            session,
            "service:slack",
            account_id=alice.id,
            refresh_token="refresh",
            scopes=[],
            identity=slack,
        )
        conversation = await Conversation.create(session, account_id=alice.id, body="Review")
        schedule = await Schedule.create(
            session,
            account=alice,
            conversation_id=conversation.id,
            tool="chat_run_task",
            arguments={"task": "Review"},
            cron="0 9 * * *",
            tool_names=["chat_run_task"],
        )
    client = DBOSClient(system_database_url=URL, dbos_system_schema=DBOS_SYSTEM_SCHEMA)
    await client.apply_schedules_async(
        [
            {
                "schedule_name": schedule.schedule_name,
                "workflow_name": RUN_SCHEDULE_WORKFLOW,
                "schedule": schedule.cron,
                "context": {"schedule_id": schedule.id},
            }
        ]
    )

    for _ in range(2):
        finished = offboard("alice@example.com", tmp_path)
        assert finished.returncode == 0, finished.stderr
        assert json.loads(finished.stdout) == {"status": "offboarded"}

    assert not await client.get_schedule_async(schedule.schedule_name)
    client.destroy()
    async with session_scope(engine) as session:
        assert not await VaultSecret.get_owner_id(session, **slack)


async def test_the_command_fails_for_an_unknown_username(engine, tmp_path):
    finished = offboard("nobody@example.com", tmp_path)

    assert finished.returncode == 1
    assert finished.stderr.endswith(
        "druks accounts offboard: No account with username nobody@example.com\n"
    )
