# Check a change

Use the [development databases](development.md) and run commands from the
repository root. Run only one backend suite against a given Postgres and
Redis pair. A second run can drop the first run’s tables.

## Backend

```bash
uv pip install -e backend/tests/druks-field_notes   # once per environment
uv run ruff check backend druks-calls scripts
uv run ruff format --check backend druks-calls scripts
uv run pytest scripts/
uv run pytest backend/ -n auto --maxprocesses=8 --dist worksteal
```

Install the proof app once per environment. For a public API change,
check the scaffold, Field Notes proof app, public guides and tests together.

Each worker gets a database such as `druks_test_gw0` and one Redis index
counting down from 15. Index zero is reserved. Use `DRUKS_TEST_DATABASE_URL`
and `DRUKS_TEST_REDIS_URL` to change the defaults. Tests that create a
database must use `druks.testing.worker_name`. DBOS integration tests also read `DRUKS_TEST_PG`. Omit `-n` to debug one test.

## Frontend

```bash
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

CI uses Node 22. Lint checks CSS variable definitions. Build checks
TypeScript before Vite.

[Chat end-to-end checks](end-to-end.md) require the installed stack.
For the calls server, run `uv run --locked pytest` from `druks-calls/`.

## Before pushing

Install [House Rules](https://github.com/getdruks/druks-house-rules) once.

```bash
uv tool install git+https://github.com/getdruks/druks-house-rules@09848170305f38b8aff018df24d3912969bed303
```

Run `git diff --check` and `druks-house-rules check --base origin/main`.
For public guides or manifest changes, run the [documentation checks](documentation.md).
