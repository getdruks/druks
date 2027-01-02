"""The home page that Druks makes for an App file: Overview, or what the app does."""

import re
from collections import defaultdict
from collections.abc import Sequence
from functools import cached_property

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload, undefer

from druks import models, ui
from druks.catalog import Catalog
from druks.core.utils.time import format_time
from druks.durable.enums import ACTIVE_STATES, RunState
from druks.durable.models import Run
from druks.settings import get_settings
from druks.ui.blocks import get_status_word
from druks.workflows import Workflow

from . import actions, constants, schemas, spec
from .app_page import AppPage, get_first_paragraph, get_header_controls
from .cells import ValueCells, get_row_status
from .forms import Connections, StartForms
from .models import RecordRow
from .questions import Question
from .runs import list_results
from .workflow_pages import list_next_runs


def get_run_status(run: Run, approved: bool | None = None) -> ui.StatusValue:
    word, tone = constants.RECENT_STATES[run.state]
    # ast-grep-ignore: rule-2 -- False records a rejection. None means no answer.
    if run.input_gate or approved is not None:
        ask = run.input_request or {}
        word = get_status_word(
            run.input_gate,
            run.state,
            is_approval=bool(ask.get("approves")),
            waiting_for=ask.get("approver"),
            approved=approved,
        )
        if approved is False:
            tone = "neutral"
    return ui.StatusValue(word, tone=tone)


class BaseHomePage(AppPage):
    """What the two home pages share: the questions for the account, and the numbers and the
    description of the app beside them."""

    @property
    def short_description(self) -> str:
        """The description of the app when it fits under the title. ``add_side_blocks`` shows
        a longer one."""
        if len(self.app.description) <= constants.HEADER_LENGTH:
            return self.app.description
        return ""

    async def add_side_blocks(self, blocks: list[ui.Block]) -> list[ui.Block]:
        """``blocks`` beside the numbers of the app and a description that is too long for the
        header, when the app has one of them."""
        side = []
        if metrics := await self.get_app_metrics():
            metrics.title = "At a glance"
            side.append(metrics)
        if not self.short_description:
            side.extend(self.list_about_sections())
        if not side:
            return blocks
        columns = [ui.Stack(blocks, gap="large"), ui.Stack(side, gap="large")]
        return [ui.Columns(columns, layout="sidebar")]

    def list_about_sections(self) -> list[ui.Section]:
        if not self.app.description:
            return []
        return [ui.Section(title="About this app", blocks=[ui.Text(self.app.description)])]

    async def list_runs_needing_attention(self) -> list[Run]:
        """The questions for the account and the failures. A run on a row is there only when
        the account can open the row, and a failure on no row only until a later run replaces
        it."""
        catalog = await Catalog.current(self.session)
        workflows = self.app.workflows.all()
        on_rows = [run_id for _, _, _, run_id, *_ in await self.list_rows_needing_attention()]
        questions = (
            Run.get_open_subjects(
                catalog,
                workflows=workflows,
                states=(RunState.PARKED,),
                include_subjectless=True,
                account=self.account,
            )
            .order_by(None)
            .subquery()
        )
        asked_on_no_row = select(questions.c.run_id).where(
            questions.c.needs_answer, ~self.has_row_page(questions)
        )
        failed_on_no_row = and_(
            Run.subject_id.is_(None),
            Run.is_run_of(workflows),
            Run.is_visible_to(self.account, catalog),
            Run.state.in_([RunState.FAILED, RunState.ORPHANED]),
            ~Run.has_newer_start(),
        )
        statement = (
            select(Run)
            .options(
                undefer(Run.subject_app),
                undefer(Run.subject_type),
                undefer(Run.subject_id),
                selectinload(Run.agent_calls),
            )
            .where(or_(Run.id.in_(on_rows), Run.id.in_(asked_on_no_row), failed_on_no_row))
        )
        return list(await self.session.scalars(statement))

    async def get_run_titles(self, runs: Sequence[Run]) -> dict[str, schemas.RowTitle]:
        """What names each of ``runs`` on a line, by the id of the run: its row when the
        account can open it, or else the run. The description names the workflow. A run on no
        subject has that name as its title, so its description gives its inputs."""
        identities = {run.id: (run.subject_app, run.subject_type, run.subject_id) for run in runs}
        rows = await self.get_rows_by_identity(list(identities.values()))
        row_titles = await self.get_row_titles(list(rows.values()))
        inputs = await self._list_input_lines([run for run in runs if not run.subject_id])
        titles = {}
        for run in runs:
            link = ui.Link(url=f"/runs/{run.id}")
            label = await run.get_label()
            if row := rows.get(identities[run.id]):
                titles[run.id] = row_titles[row].model_copy(update={"description": label})
            elif run.subject_id:
                titles[run.id] = schemas.RowTitle(run.subject_key, link=link, description=label)
            else:
                titles[run.id] = schemas.RowTitle(
                    label, link=link, description=inputs.get(run.id, "")
                )
        return titles

    async def _list_input_lines(self, runs: Sequence[Run]) -> dict[str, str]:
        """Two inputs of each of ``runs``, by the id of the run. Only plain inputs can name a
        run. In particular a sign-in contains a vault id."""
        cells = {
            run.id: [
                ValueCells(entry, self.clock)
                for entry in self.app.workflows.get(run.kind).manifest.inputs
                if entry.type in ("text", "number", "boolean", "time") and not entry.many
            ]
            for run in runs
        }
        ids = [run_id for run_id, entries in cells.items() if entries]
        given = await Run.list_inputs(self.session, ids)
        lines = {}
        for run_id, values in given.items():
            parts = []
            for entry in cells[run_id]:
                text = entry.get_text(values.get(entry.field.name))
                part = f"{entry.field.get_label()}: {text}"
                if text and len(part) <= 60 and "\n" not in part:
                    parts.append(part)
            lines[run_id] = " · ".join(parts[:2])
        return lines

    async def get_questions_section(
        self, runs: Sequence[Run], titles: dict[str, schemas.RowTitle]
    ) -> ui.Section:
        """The questions that ``runs`` wait on, longest wait first."""
        if not runs:
            return ui.Section(title="Needs you", blocks=[ui.Text("Nothing needs you.")])
        is_short = len(runs) <= constants.SHORT_QUESTIONS
        items = [
            (await Question.read(self.session, run)).get_item(titles[run.id], is_short=is_short)
            for run in sorted(runs, key=lambda run: (run.input_requested_at, run.id))
        ]
        items[0].primary = len(items) == 1
        return ui.Section(title="Needs you", count=len(items), blocks=[ui.List(items)])


class OverviewPage(BaseHomePage):
    """Activity and the first useful action for the account. Before the app has a run or a row
    that the account sees, the page offers the action that gives it one."""

    async def read(self) -> ui.Page:
        starts = StartForms(self.forms, self.manifest.overview_workflows)
        actions_to_start = await starts.list_actions()
        connections = Connections(self.forms, None, starts)
        await connections.read()
        offered = [
            action for action in actions_to_start if action.operation not in connections.disabled
        ]
        add = await self._find_add_control()
        footer = [*self._list_chat_blocks(starts.for_chat), *connections.links]
        options = {
            "overview": True,
            "forms": self.forms.options,
            "disabled_starts": connections.disabled,
            "is_refreshed_with_dock": True,
        }
        if not await self._has_content():
            first = add or next(iter(offered), None)
            others = [action for action in actions_to_start if action is not first]
            return schemas.ListPage(
                self.app.title,
                controls=get_header_controls(others),
                blocks=[*connections.notices, *self._list_first_blocks(first), *footer],
                **options,
            )

        attention = await self.list_runs_needing_attention()
        recent = await self._list_recent_runs(attention)
        questions = [run for run in attention if run.state == RunState.PARKED]
        blocks = [
            *connections.notices,
            *await self._list_work_sections(attention, recent),
            *footer,
        ]
        primary = None
        if not questions:
            going = [*attention, *(run for run in recent if run.state in ACTIVE_STATES)]
            busy = {
                actions.get_start_operation(self.app.workflows.get(run.kind).manifest)
                for run in going
            }
            free = [action for action in offered if action.operation not in busy]
            primary = next(iter(free), add)
        elif len(questions) > 1:
            primary = add
        has_action = primary or add or len(questions) == 1
        if connections.notices and connections.notices[0].controls and not has_action:
            connections.notices[0].controls[0].tone = "primary"
        return schemas.ListPage(
            self.app.title,
            description=self.short_description,
            question_count=len(questions),
            controls=get_header_controls(actions_to_start, add=add, primary=primary),
            blocks=await self.add_side_blocks(blocks),
            **options,
        )

    async def _find_add_control(self) -> ui.Link | ui.Action | None:
        """The add of the first list or view of the column that has one."""
        rows_of_views = {view.name: view.table.rows for view in self.manifest.views}
        for name in self.manifest.navigation_names:
            record = self.get_model(rows_of_views.get(name, name)).record
            if add := await self.get_add_control(record):
                return add

    def _list_chat_blocks(self, workflows: Sequence[spec.AppWorkflow]) -> list[ui.Block]:
        blocks = []
        for workflow in workflows:
            text = f"“{workflow.get_label()}” is started from Chat: a form cannot hold its inputs."
            blocks.extend([ui.Text(text), ui.Link("Open Chat", url="/chat")])
        return blocks

    async def _has_content(self) -> bool:
        """Whether the account sees a run or a row of the app."""
        if await Run.list_recent(self.session, self.app.workflows.all(), self.account, 1):
            return True
        for record in self.manifest.records:
            rows = self.get_model(record.name).get_visible_rows(self.account)
            if await self.session.scalar(select(rows.c.id).limit(1)):
                return True
        return False

    def _list_first_blocks(self, first: ui.Action | ui.Link | None) -> list[ui.Block]:
        """What the page shows before the app has a run or a row. ``first`` is the action that
        gives it one."""
        text = "Questions for you, failures and recent work show here."
        controls = []
        if first:
            text += f" Start with “{first.label}”."
            first.tone = "primary"
            controls.append(first)
        return [
            ui.EmptyState("Nothing here yet", description=text, controls=controls),
            *self.list_about_sections(),
        ]

    async def _list_recent_runs(self, attention: Sequence[Run]) -> list[Run]:
        """The newest runs without ``attention``, which the page shows above them."""
        shown = {run.id for run in attention}
        limit = constants.RECENT_RUNS + len(shown)
        workflows = self.app.workflows.all()
        latest = await Run.list_recent(self.session, workflows, self.account, limit)
        return [run for run in latest if run.id not in shown][: constants.RECENT_RUNS]

    async def _list_work_sections(
        self, attention: Sequence[Run], recent: Sequence[Run]
    ) -> list[ui.Section]:
        titles = await self.get_run_titles([*attention, *recent])
        questions = [run for run in attention if run.state == RunState.PARKED]
        failures = [run for run in attention if run.state != RunState.PARKED]
        sections = []
        if questions or not failures:
            sections.append(await self.get_questions_section(questions, titles))
        if failures:
            sections.append(await self._get_failures_section(failures, titles))
        if recent:
            sections.append(await self._get_recent_section(recent, titles))
        coming = await self._list_calendar_sections()
        sections.extend(coming)
        if not coming and not recent:
            sections.extend(await self._list_latest_sections())
        return sections

    async def _get_failures_section(
        self, runs: Sequence[Run], titles: dict[str, schemas.RowTitle]
    ) -> ui.Section:
        """The work of ``runs`` that failed or stopped, newest first."""
        retryable = await Run.list_retryable_ids(self.session, runs, self.account)
        items = []
        for run in sorted(runs, key=lambda run: run.updated_at, reverse=True):
            title = titles[run.id]
            item = schemas.WorkItem(
                title.text,
                link=title.link,
                image=title.image,
                meta=title.description,
                asked_at=run.updated_at,
                state=get_run_status(run),
                detail=get_first_paragraph(run.failure_message),
                button="Open",
            )
            if run.id in retryable:
                item.retry = run.id
            items.append(item)
        heading = "Failed"
        if any(run.state != RunState.FAILED for run in runs):
            heading = "Failed or stopped"
        return ui.Section(title=heading, count=len(items), blocks=[ui.List(items)])

    async def _get_recent_section(
        self, runs: Sequence[Run], titles: dict[str, schemas.RowTitle]
    ) -> ui.Section:
        """What ``runs`` did, each with its failure or the start of what it gave."""
        approvals = await Run.approval_answers(self.session, runs)
        runs_by_kind = defaultdict(list)
        for run in runs:
            runs_by_kind[run.kind].append(run)
        results = {}
        for kind, runs_of_kind in runs_by_kind.items():
            workflow = self.app.workflows.get(kind).manifest
            names = workflow.list_text_outputs(self.manifest.instructions)
            results |= await list_results(self.session, names, runs_of_kind)
        items = []
        for run in runs:
            title = titles[run.id]
            # The first sentence of a result is enough on a line.
            result, *_ = re.split(r"(?<=[.!?])\s+", results.get(run.id, ""), maxsplit=1)
            items.append(
                schemas.WorkItem(
                    title.text,
                    link=title.link,
                    image=title.image,
                    meta=title.description,
                    asked_at=run.created_at,
                    state=get_run_status(run, approvals.get(run.id)),
                    detail=get_first_paragraph(run.failure_message) or result,
                )
            )
        return ui.Section(
            name="recent",
            title="Recent activity",
            controls=[ui.Link("Open Activity", url="/events")],
            blocks=[ui.List(items)],
        )

    async def _list_latest_sections(self) -> list[ui.Section]:
        """The rows that changed last in the first two lists of the column that have rows."""
        sections = []
        for name in self.manifest.navigation_record_names:
            model = self.get_model(name)
            statement = (
                select(model)
                .where(model.is_visible_to(self.account))
                .order_by(model.updated_at.desc(), model.id.desc())
                .limit(5)
            )
            rows = list(await self.session.scalars(statement))
            if rows and len(sections) < 2:
                sections.append(await self._get_latest_section(model, rows))
        return sections

    async def _get_latest_section(
        self, model: type[RecordRow], rows: Sequence[RecordRow]
    ) -> ui.Section:
        cells = await self.get_title_cells(model, rows)
        items = [
            schemas.WorkItem(
                cells[row.id].text,
                link=cells[row.id].link,
                image=cells[row.id].image,
                meta=get_row_status(row).default,
                asked_at=row.updated_at,
                detail=cells[row.id].description,
            )
            for row in rows
        ]
        link = self.get_list_link(model.record)
        return ui.Section(
            title=f"Latest {model.record.get_label_plural()}",
            controls=[ui.Link("Show all", page=link.page)],
            blocks=[ui.List(items)],
        )

    async def _list_calendar_sections(self) -> list[ui.Section]:
        """The next five times on the calendar of each list of the column. A row with two times
        from now is there two times."""
        sections = []
        for record_name in self.manifest.navigation_record_names:
            model = self.get_model(record_name)
            if any(view.calendar for view in model.record.views):
                sections.extend(await self._list_coming_sections(model))
        return sections

    async def _list_coming_sections(self, model: type[RecordRow]) -> list[ui.Section]:
        record = model.record
        zone = self.clock.zone
        calendar = record.get_view("calendar").calendar
        events = model.select_calendar_rows(self.account, calendar)
        statement = (
            events.where(events.selected_columns.moment >= self.clock.now)
            .add_columns(func.count().over())
            .limit(5)
        )
        entries = (await self.session.execute(statement)).all()
        if not entries:
            return []
        rows = {row.id: row for row, *_ in entries}
        cells = await self.get_title_cells(model, list(rows.values()))
        _, field = record.find_listed_field(calendar.time, model.records)
        field = field or record.fields_by_name[calendar.time]
        items = []
        for row, moment, listed, _ in entries:
            cell = cells[row.id]
            parts = [
                f"{field.get_label()} {format_time(moment, zone)}",
                listed.get_title(zone) if listed else "",
                cell.description,
            ]
            items.append(
                schemas.WorkItem(
                    cell.text,
                    link=cell.link,
                    image=cell.image,
                    meta=" · ".join(part for part in parts if part),
                    detail=get_row_status(row).default,
                )
            )
        link = self.get_list_link(record)
        section = ui.Section(
            name=f"next_{models.snake_name(record.name)}",
            title=f"{record.get_label_plural()} coming up",
            controls=[ui.Link("Open calendar", page=link.page, arguments={"view": "calendar"})],
            blocks=[ui.List(items)],
        )
        *_, total = entries[0]
        if total > len(items):
            section.count = total
        return [section]


class WorkflowsPage(BaseHomePage):
    """The home of an app with no list and no workflow that a person starts there: its
    questions, and what each of its workflows does."""

    async def read(self) -> ui.Page:
        attention = await self.list_runs_needing_attention()
        questions = [run for run in attention if run.state == RunState.PARKED]
        blocks = []
        if self.manifest.workflows:
            titles = await self.get_run_titles(questions)
            blocks.append(await self.get_questions_section(questions, titles))
        blocks.extend(await self._list_workflow_blocks(has_questions=bool(questions)))
        return schemas.ListPage(
            self.app.title,
            description=self.short_description,
            overview=True,
            question_count=len(questions),
            blocks=await self.add_side_blocks(blocks),
            is_refreshed_with_dock=True,
        )

    @cached_property
    def _inbox(self) -> ui.Link:
        return ui.Link("Open Inbox", url="/")

    async def _list_workflow_blocks(self, *, has_questions: bool) -> list[ui.Block]:
        workflows = self.app.workflows.all()
        if not workflows:
            return [
                ui.EmptyState(
                    "Nothing to do here",
                    description="This app has nothing to show yet.",
                    controls=[self._inbox],
                )
            ]
        items = [await self._get_workflow_item(workflow) for workflow in workflows]
        blocks = [ui.Section(title="What this app does", blocks=[ui.List(items)])]
        asks = any(step.ask for workflow in workflows for step in workflow.manifest.steps)
        if asks and not has_questions:
            text = "When it has a question for you, it shows here and in the Inbox."
            blocks.extend([ui.Text(text), self._inbox])
        return blocks

    async def _get_workflow_item(self, workflow: type[Workflow]) -> schemas.WorkItem:
        """A line with the last run of ``workflow``, its next time and what starts it."""
        session = self.session
        item = schemas.WorkItem(
            workflow.get_label(),
            meta="Not run yet",
            description=" · ".join(self._list_triggers(workflow)),
        )
        for run in await Run.list_recent(session, [workflow], self.account, 1):
            item.meta = ""
            item.link = ui.Link(url=f"/runs/{run.id}")
            item.asked_at = run.created_at
            item.state = get_run_status(run)
            item.detail = run.failure or ""
            if await Run.list_retryable_ids(session, [run], self.account):
                item.retry = run.id
        record = (await Catalog.current(session)).workflows[workflow.kind]
        if schedule := await record.get_schedule(session):
            item.schedule = schedule
            item.zone = get_settings().timezone
            if await record.has_enabled_schedule(session):
                item.next_at = next(iter(list_next_runs(schedule, 1)), None)
            else:
                item.meta = "Paused"
        return item

    def _list_triggers(self, workflow: type[Workflow]) -> list[str]:
        declaration = workflow.manifest
        runs = declaration.runs
        records = workflow.records
        workflows = {each.name: each for each in self.manifest.workflows}
        triggers = [f"When {spec.make_label(event.replace('.', '_'))}" for event in runs.on_event]
        if runs.on_record_add:
            triggers.append(f"When a {records[declaration.record].get_label()} is added")
        for change in runs.on_record_change:
            name, _, field_name = change.partition(".")
            changed = records[name]
            if field_name:
                changed = changed.fields_by_name[field_name]
            triggers.append(f"When {changed.get_label()} changes")
        for name in runs.on_workflow_finished:
            label = spec.make_label(name)
            if name in workflows:
                label = workflows[name].get_label()
            triggers.append(f"When “{label}” finishes")
        return triggers
