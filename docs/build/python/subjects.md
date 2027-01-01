---
title: "Attach runs to a subject"
---

A subject is what your runs are about, such as a repository, a work item, or a
pull request. Set `subject = Repository` on the [Sweep workflow](/build/python/workflows). Pass a `Repository` instance when you start it.

This declaration lets Druks show subject history and available actions before a
run exists. `start()`, `cancel()`, and `Gate.answer()` enforce the declaration.
A workflow with a subject starts with an instance of that class. A workflow
without a subject passes `subject=None`.

## Store a subject in the database

For an editable database row, subclass `StoredSubject`. The class name determines the subject type.
`Repository` becomes `repository`. A class that sets `subject_type` in its body
keeps that name instead.

```python
from druks.db import StoredSubject
from sqlalchemy.orm import Mapped

class Repository(StoredSubject):
    full_name: Mapped[str]

    def __str__(self) -> str:
        return self.full_name
```

Druks shows `__str__` on runs, in Activity and on the board. The default name combines the type and ID, such as `repository 7`. Two subjects can have the same display name.

In Night Watch, Druks supplies the table `night_watch_repository`, an `id`, timestamps `created_at` and `updated_at` and methods `create()`, `save()` and `delete()`. The board lists up to 100 rows, most recently updated first, unless you declare another order.

To show only each caller’s own rows, include this field on `Repository`.

```python
owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
```

`await Repository.list_for_account(account)` uses `Repository.is_visible_to(account)` to filter rows. Use `row.is_visible_to(account)` for a single row. Without `owner_id`, the board is shared. With it, a caller sees only matching rows. Map `owner_id` to a column, and do not override `is_visible_to` or `is_owned_by`. Druks reads only that column for Activity, and does not start with another rule. A null owner matches only a caller with no account.

## Use an external identity

Subclass `Subject` if another system owns the record. Druks uses the ID as the display name by default.

```python
from druks.accounts import Account
from druks.workflows import Subject, SubjectSummary

class PullRequest(Subject):
    @classmethod
    async def list_summaries(cls, account: Account | None) -> list[SubjectSummary]:
        return [pull_request.get_summary() for pull_request in await cls.list_open()]
```

By default, any ID resolves to a subject.

Override `get_or_none(id)` to reject an invalid shape. For example,
`owner/repo#7` is a pull request. `nonsense` returns a 404.
`await PullRequest.get(id=subject_id)` raises `ObjectNotFound` for it, the same
as `Model.get`. Code that already has the parts builds the subject directly:
`PullRequest(id=f"{repo}#{number}")`.

A workflow’s external subject must implement `list_summaries()` or the app fails to load. Druks passes the caller’s `Account`, or `None` outside a request. This example shares all open pull requests. For private records, apply the same `is_visible_to(account)` rule to the list and each subject.

## Start a run for a subject

Druks serves a board, detail pages and a live stream under `/api/apps/<app>/<subject_type>`. For example, `Repository` uses `/api/apps/night_watch/repository`. A detail page shows the summary, run status, timeline, agent calls, artifacts and active question. The status includes the phase while a run starts or waits.

A workflow can declare a subject from another app, such as Software Factory's
`PullRequest`. Your board then lists the subjects that your workflows keep open.
Your board, your home page, and the `ui.SubjectStatus` and `ui.GateControls` on
your pages read only your workflows' runs. A subject’s detail page shows runs across apps subject to the caller’s access. See [run state and decisions](/build/ui/runs).

Pass the instance when you start work, answer a gate or publish an event.

```python
await Sweep.start(subject=repository, repo=repository.full_name)
```

Inside the workflow, use `await self.subject` to load the current subject. A run can park on a gate for three days.
After resume, it reads the current row. If the row no longer exists, the subject
does not resolve.

## Read status

Your app names domain outcomes. For example, a work item ships or an operator
cancels it. Druks owns the active run state. Read this state from the status:

```python
status = await repository.get_status()
if status.is_parked:
    ...
```

`status.is_parked` is true when a run stopped to ask a person something.
`status.kind` names the workflow of the current run. `status.gate`
names the question that the run stopped on. `status.phase` names the step of a
running run, such as `queued_for_vm`.

A subject that Druks did not run has no state. `status.state` and `status.run`
are both None. `await repository.get_status(workflow=Sweep)` narrows the read to
one workflow's runs. It answers the same way when the subject has no run of
that kind.

For a list, `get_statuses()` reads the statuses together and returns a mapping keyed by ID.

```python
summaries = await Repository.list_summaries(account)
statuses = await Repository.get_statuses([summary.id for summary in summaries])
```

`get_status()`, `get_statuses()`, and `list_open()` count the runs
of the workflows of the app that defines the subject. A run of another app on the
same subject does not show. On a subject from another app, pass your workflow:
`get_status(workflow=Sweep)` or `list_open(workflows=[Sweep])`.

On a dashboard page, pass the subject to [`ui.SubjectStatus(repository)`](/build/ui/runs). Druks reads the statuses for the page when it serves it.
