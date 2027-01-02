---
title: "Test an app"
---

Use `uv run druks check app night_watch` in the [generated project](/writing-an-app) to validate app discovery, subjects, pages, operations and routes. This check needs no database.

## Configure the test services

Create a dedicated PostgreSQL database for the generated tests. `DRUKS_TEST_DATABASE_URL` defaults to `postgresql+psycopg://druks:druks@localhost:5432/druks_test`. The pytest plugin creates `citext` and app tables, then applies DBOS migrations. It keeps existing schemas.

**The `druks_redis` fixture runs `FLUSHDB`.** If your tests request this fixture, use a dedicated index. `DRUKS_TEST_REDIS_URL` defaults to `redis://127.0.0.1:6379/15`.

In `tests/test_app.py`, make sure the [Echo test](#test-a-workflow) requests `druks_db`. Then run `uv run pytest` from the project directory. Look for `2 passed`.

## Request fixtures

Installing Druks registers these fixtures automatically.

| Fixture | Contract |
| --- | --- |
| `druks_db` | A SQLAlchemy `AsyncSession` bound to a per-test transaction. Commits become savepoints. Teardown rolls the outer transaction back. |
| `druks_client` | An authenticated `httpx.AsyncClient` with installed apps mounted. It shares the connection of `druks_db`. A request starts with no session bound, as in production. |
| `druks_redis` | The test Redis database, flushed before the test. |
| `druks_without_dispatch` | Workflow starts and run-phase writes become no-ops. Use it in tests that start no durable engine. |
| `druks_without_remote_config` | Every `.druks` namespace lookup misses. Prompts then resolve to bundled templates. Config resolves to its declared defaults. |

## Test a subscriber

Publish the signal or send the request, then assert. The tests launch no `worker`, so the plugin runs the subscribers itself: after a request answers, and at once when the test publishes. What a request rolls back reaches no subscriber. A subscriber that raises fails the test at that call, with no second try.

```python
async def test_an_approved_report_is_filed(druks_db, druks_client):
    report = await Report.create(title="Night sweep")
    response = await druks_client.post(f"/api/apps/night_watch/reports/{report.id}/approve")
    assert response.status_code == 204
    await druks_db.refresh(report)
    assert report.filed
```

## Test a workflow

Use `run_workflow` with `druks_db` for a single-operation `run()` workflow. The fixture supplies the session for the test account. The helper runs the body without checkpoints, lifecycle events or retries. It raises `ResultNotJson` for a result that fails a real run.

```python
from druks.testing import run_workflow
from druks_night_watch.workflows import Echo


async def test_echo_returns_its_message(druks_db):
    assert await run_workflow(Echo, message="hello") == "hello"
```

For `run_multistep()`, test the individual operations or run the workflow with the durable engine.

## Prepare run data

For a test that uses a `Sweep` workflow on a repository and a `NightWatch.write_report` instruction, create the run and call like this.

```python
from druks.testing import seed_call, seed_run

run = await seed_run(
    druks_db,
    kind=Sweep.kind,
    subject=repository,
    state="running",
)
call = await seed_call(
    druks_db,
    run,
    NightWatch.write_report.id,
    status="running",
)
```

`seed_run` writes both the run row and its DBOS workflow status. That status
determines `Run.state`. `seed_run` requires `kind`. If you seed
`state="parked"`, pass `input_gate`. `seed_call` accepts an instruction's string
ID.
