---
title: "Define and migrate app tables"
---

Models subclass `druks.db.Model`. Druks names the table for the app and the
class: `Report` in `night_watch` is the table `night_watch_report`. A class that
sets `__tablename__` keeps it. Start each table name with `<app>_`.

```python
from sqlalchemy.orm import Mapped, mapped_column

from druks.db import Model

class Report(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    repo: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str]
```

A model reads and writes by field:

```python
report = await Report.create(repo="acme/widgets", status="open")
report = await Report.get(id=report.id)
report = await Report.get_or_none(repo="acme/widgets")
reports = await Report.all()
open_reports = await Report.filter(status="open")
report.status = "closed"
await report.save()
await report.delete()
```

`get` raises `ObjectNotFound` on a miss. A route returns HTTP 404. A page shows an empty state with a link back. `get_or_none` returns `None` on a miss. Both raise `MultipleResultsFound` for duplicate matches. Use unique lookup fields.

`all` returns every row. `filter` requires at least one field and matches all supplied values. Both use primary key order unless the model declares another order. For example, sort by repository name with this class declaration.

```python
class Report(Model, ordering=("repo",)):
    ...
```

Druks reads a text value as its column's type. An id from a URL then
finds its row. For a read that needs a limit, a different order, or a filter
other than equality, write `select()`:

```python
from sqlalchemy import select

from druks.db import db_session

reports = await db_session().scalars(
    select(Report).where(Report.status != "closed").order_by(Report.repo).limit(20)
)
```

A `Mapped[datetime]` column stores UTC. A `Mapped[SomeStrEnum]` or
`Mapped[SomeLiteral]` column stores its value as text under a CHECK constraint of
the allowed values. A `Mapped[list]` or `Mapped[dict]` column is JSONB. A typed
one such as `Mapped[list[dict]]` names the type,
`mapped_column(JSONB)`. Encrypted columns come from
`druks.db.fields`: `EncryptedTextField` and `EncryptedJsonField`, with their
value types `Secret` and `SecretsMapping`.

## Apply a migration

Generate the app’s revision after the model is importable. Review it before running `init-db`.

```bash
uv run druks makemigrations night_watch -m "add reports"
uv run druks init-db
```

Druks scopes autogeneration to the tables that the app's package declares. It names
the revisions `night_watch_0001`, `night_watch_0002`, and so on. It writes the version to
`alembic_version_night_watch`. Never write a revision manually. The one change
that Alembic does not detect is a new member of an enum. That change needs one
`drop_constraint` and one `create_check_constraint`.

Druks supports Postgres 16 and newer. A model or revision uses only what 16
has. For example, do not use the SQL function `uuidv7()`, virtual generated
columns, or `RETURNING OLD/NEW`. Make a UUIDv7 in Python, as Druks does.
