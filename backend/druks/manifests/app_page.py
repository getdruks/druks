"""What each page that Druks makes for an App file shares with the other ones."""

from collections import defaultdict
from collections.abc import Sequence
from functools import cached_property

from sqlalchemy import select

from druks import models, ui
from druks.durable.enums import RunState
from druks.durable.models import Run
from druks.durable.schemas import SubjectStatus
from druks.prompts.resolver import render_text

from . import cells, schemas, spec
from .forms import Add, FormFields
from .models import RecordRow
from .questions import Question
from .reads import AppReads


def get_header_controls(
    starts: Sequence[ui.Action],
    *,
    edit: ui.Link | None = None,
    add: ui.Link | ui.Action | None = None,
    primary: ui.Link | ui.Action | None = None,
) -> list[ui.Link | ui.Action | ui.Menu]:
    """Keep the main action in reach. A menu cannot hold another menu."""
    if primary:
        primary.tone = "primary"
    has_menu = len(starts) >= 3
    tasks = [ui.Menu("Start a task", starts)] if has_menu else starts
    controls = [control for control in [edit, *tasks, add] if control]
    if len(controls) < 2:
        return controls
    if len(controls) == 2 and sum(len(control.label) for control in controls) <= 40:
        return controls
    main = primary or controls[0]
    if has_menu and primary in starts:
        main = tasks[0]
    others = controls
    if has_menu and main is not tasks[0]:
        others = [edit, *starts, add]
    return [
        ui.Menu("More", [control for control in others if control and control is not main]),
        main,
    ]


def get_first_paragraph(failure: str | None) -> str:
    """The first paragraph of ``failure``, which is enough on a line."""
    return (failure or "").partition("\n\n")[0]


class AppPage(AppReads):
    """One page of an App file as one account sees it. Each kind of page is a class."""

    @cached_property
    def forms(self) -> FormFields:
        return FormFields(self.session, self.account, self.app)

    @property
    def clock(self) -> cells.Clock:
        return self.forms.clock

    async def read(self) -> ui.Page:
        raise NotImplementedError

    async def get_statuses(
        self, model: type[RecordRow], rows: Sequence[RecordRow]
    ) -> dict[int, SubjectStatus]:
        """Where the work on each of ``rows`` stands, by the id of the row. A record that no
        workflow works on gives none."""
        if model.record.name not in self.manifest.subjects:
            return {}
        identities = {row.id: (self.app.name, model.subject_type, str(row.id)) for row in rows}
        statuses = await self.app.get_statuses_for_subjects(
            self.session, list(identities.values()), self.account
        )
        return {row_id: statuses[identity] for row_id, identity in identities.items()}

    async def get_title_cells(
        self,
        model: type[RecordRow],
        rows: Sequence[RecordRow],
        values: dict[int, dict] | None = None,
    ) -> dict[int, schemas.RowTitle]:
        """The cell that names each of ``rows`` as the list of its record shows the row, by the
        id of the row. ``values`` holds what a template reads of each row."""
        if not values:
            counted = model.record.counted_fields if model.record.title_description else []
            values = await model.get_row_values(self.session, rows, self.account, counted)
        pictures = await model.get_pictures(self.session, rows)
        titles = {}
        for row in rows:
            cell = schemas.RowTitle(
                row.get_title(self.clock.zone),
                link=cells.get_title_link(row),
                thumbnail=bool(model.record.image_field),
                description=await cells.get_title_line(row, values[row.id], self.clock),
            )
            if cells.is_picture(picture := pictures.get(row.id)):
                cell.image = ui.FileSummary.model_validate(picture)
            titles[row.id] = cell
        return titles

    async def get_row_titles(self, rows: Sequence[RecordRow]) -> dict[RecordRow, schemas.RowTitle]:
        """The title of each of ``rows``, with its page and its picture. The rows can be of
        more than one record."""
        rows_by_model = defaultdict(list)
        for row in rows:
            rows_by_model[type(row)].append(row)
        titles = {}
        for model, listed in rows_by_model.items():
            pictures = await model.get_pictures(self.session, listed)
            for row in listed:
                titles[row] = schemas.RowTitle(
                    row.get_title(self.clock.zone), link=ui.Link(subject=row)
                )
                if cells.is_picture(picture := pictures.get(row.id)):
                    titles[row].image = ui.FileSummary.model_validate(picture)
        return titles

    async def get_requests(self, ids: Sequence[str | None]) -> dict[str, Question]:
        """The question that each of the runs ``ids`` waits on, by the id of the run."""
        if not ids:
            return {}
        runs = await self.session.scalars(select(Run).where(Run.id.in_(ids)))
        return {run.id: await Question.read(self.session, run) for run in runs}

    async def get_listed_row_facts(
        self, model: type[RecordRow], rows: Sequence[RecordRow]
    ) -> dict[int, list[ui.StatusValue]]:
        """What each of ``rows`` says about the work on the rows that it lists, such as
        "2 Quotes need you", by its id. Each fact is one record and one state, in the order of
        the lists, and links to the row or to the list of the rows."""
        if not rows or not self.manifest.list_listed_subjects(model.record):
            return {}
        statement = await self.select_listed_work(model)
        owner_id = statement.selected_columns.owner_id
        found = (
            await self.session.execute(statement.where(owner_id.in_([row.id for row in rows])))
        ).all()
        named_rows = await self.get_rows_by_identity(
            [(self.app.name, subject_type, row_id) for _, subject_type, row_id, *_ in found]
        )
        groups = defaultdict(list)
        for owner, subject_type, row_id, needs_answer, state in found:
            named = named_rows[self.app.name, subject_type, row_id]
            groups[owner, subject_type, needs_answer, state].append(named)
        facts = defaultdict(list)
        for (owner, _, needs_answer, state), listed in groups.items():
            fact = self._get_listed_fact(listed, needs_answer, state)
            if len(listed) > 1 and model.has_page():
                list_name = model.record.find_list_of(listed[0].record).name
                fact.link = ui.Link(
                    page=f"{model.subject_type}.{list_name}", arguments={"row_id": str(owner)}
                )
            facts[owner].append(fact)
        return facts

    def _get_listed_fact(
        self, listed: Sequence[RecordRow], needs_answer: bool, state: RunState
    ) -> ui.StatusValue:
        first = listed[0]
        is_one = len(listed) == 1
        title = first.record.get_count(len(listed))
        if is_one:
            title = f"“{first.get_title(self.clock.zone)}”"
        tone = "danger"
        if needs_answer:
            reason = "needs you" if is_one else "need you"
            tone = "warning"
        elif state == RunState.FAILED:
            reason = "failed"
        else:
            reason = "was stopped" if is_one else "were stopped"
        return ui.StatusValue(f"{title} {reason}", tone=tone, link=ui.Link(subject=first))

    async def get_add_control(
        self, record: spec.Record, owner: RecordRow | None = None
    ) -> ui.Link | ui.Action | None:
        """What adds a row of ``record``: the page of the package, the page of a long form, or
        else the form itself. On the page of ``owner``, the new row goes in its list."""
        name = models.snake_name(record.name)
        add = Add(self.app, record, owner)
        if not owner and (page := self.find_page(f"/{name}/add")):
            is_from_package = page.name != f"add:{name}"
            if is_from_package or add.has_form and add.needs_page:
                return ui.Link(page.label, page=page.name, icon="plus")
        if add.has_form:
            return await add.get_action(self.forms)

    async def get_app_metrics(self, *, drops_zeros: bool = False) -> ui.Metrics | None:
        """The ``metrics`` of the App file, on Overview, each record list and each app view.
        They count the rows that the account sees, each field of the app in the same query. A
        description reads each number as ``app.<name>``."""
        manifest = self.manifest
        if not manifest.metrics:
            return
        columns = []
        for field in manifest.fields:
            model = self.get_model(field.path.partition(".")[0])
            columns.append(model.select_counted_field(field, self.account).scalar_subquery())
        numbers = (await self.session.execute(select(*columns))).one()
        values = {}
        numbers_shown = {}
        for field, number in zip(manifest.fields, numbers, strict=True):
            values[field.name] = number
            numbers_shown[field.name] = cells.ValueCells(field, self.clock).get_value_cell(number)
        entries = [entry for entry in manifest.metrics if values[entry.field] or not drops_zeros]
        descriptions = [await render_text(entry.description, app=values) for entry in entries]
        if entries:
            return self.make_metrics(manifest, entries, numbers_shown, descriptions)

    def make_metrics(
        self,
        holder: spec.App | spec.Record,
        entries: Sequence[spec.Metric],
        numbers_shown: dict[str, ui.Value],
        descriptions: Sequence[str],
    ) -> ui.Metrics:
        """The numbers ``entries`` of ``holder``, the app or a record, each with the small line
        under it. ``numbers_shown`` gives what each number shows, by the name of its field."""
        metrics = []
        for entry, description in zip(entries, descriptions, strict=True):
            cell = numbers_shown[entry.field]
            if not cell.to_text():
                cell = ui.TextValue("None yet")
            label = entry.label or holder.fields_by_name[entry.field].get_label()
            metrics.append(ui.Metric(label, cell, description=description))
        return ui.Metrics(metrics)
