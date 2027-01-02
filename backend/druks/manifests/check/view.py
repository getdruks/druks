"""The ways to show the list of a record."""

from abc import ABC, abstractmethod
from collections.abc import Iterator

from druks.manifests import spec
from druks.manifests.exceptions import Refusal

from .base import Check


class ViewCheck(Check, ABC):
    """The check of ``view``, one way to show the rows of ``record``."""

    def __init__(
        self,
        parent: Check,
        place: str,
        record: spec.Record,
        view: spec.Table | spec.Calendar | spec.Chart | spec.Timeline,
    ) -> None:
        super().__init__(parent, place)
        self.record = record
        self.fields = record.fields_by_name
        self.view = view

    @abstractmethod
    def list_refusals(self) -> Iterator[Refusal]: ...


class ChartCheck(ViewCheck):
    """A chart needs one category field and one or more number fields, each named once. A pie
    takes one number field."""

    def list_refusals(self) -> Iterator[Refusal]:
        chart = self.view
        category = self.fields.get(chart.categories)
        if not category or category.many or not category.get_type(self.records).is_category:
            yield self.refuse(
                "categories",
                f"'{chart.categories}' gives no single category. Name a field "
                "that holds one text, number, time, user or linked row. "
                "A markdown field gives no category.",
            )
        if chart.kind == "pie" and len(chart.series) != 1:
            yield self.refuse("series", "A pie takes one series. Name one number field.")
        for position, name in enumerate(chart.series):
            field = self.fields.get(name)
            if not field or not field.holds_one("number"):
                yield self.refuse(
                    f"series.{position}",
                    f"'{name}' gives no single number. Name a field of type 'number'.",
                )
            elif name in chart.series[:position]:
                yield self.refuse(
                    f"series.{position}", f"'{name}' occurs twice in series. Name it once."
                )


class TimelineCheck(ViewCheck):
    """A timeline needs one time field on the row itself."""

    def list_refusals(self) -> Iterator[Refusal]:
        field = self.fields.get(self.view.time)
        if not field or not field.holds_one("time"):
            yield self.refuse(
                "time",
                f"'{self.view.time}' gives no single time. Name one field of type "
                "'time' of the record.",
            )


class CalendarCheck(ViewCheck):
    """A calendar needs a time on the row or on the rows that it lists."""

    def list_refusals(self) -> Iterator[Refusal]:
        name = self.view.time
        field = self.fields.get(name)
        if "." in name:
            holder, field = self.record.find_listed_field(name, self.records)
            if not holder:
                yield self.refuse(
                    "time",
                    f"'{name.partition('.')[0]}' in '{name}' lists no rows. Start with a "
                    "'many' field of a record type.",
                )
                return
        if not field or not field.holds_one("time"):
            yield self.refuse(
                "time", f"'{name}' gives no single time. Name one field of type 'time'."
            )


class TableCheck(ViewCheck):
    """A group needs a field with choices, a time, a link to one row, or ``status`` on a record
    with a workflow. Each name of ``sort`` needs a field with one plain value, and ``sort``
    names a field once. A ``-`` reverses its order."""

    def list_refusals(self) -> Iterator[Refusal]:
        table = self.view
        if table.group == "status":
            if self.record.name not in self.file.manifest.subjects:
                yield self.refuse(
                    "group",
                    f"No workflow works on '{self.record.name}'. Remove 'group: status' or "
                    "give the record a workflow.",
                )
        elif table.group:
            group = self.fields.get(table.group)
            if not (group and self.can_group(group)):
                yield self.refuse(
                    "group",
                    f"'{table.group}' cannot group rows. Name a single field with "
                    "'choices', a time or a link to one row.",
                )
        names = [entry.removeprefix("-") for entry in table.sort]
        for position, name in enumerate(names):
            field = self.fields.get(name)
            if (
                not field
                or not field.holds_one_plain_value
                or field.get_type(self.records).is_document
            ):
                yield self.refuse(
                    f"sort.{position}",
                    f"'{table.sort[position]}' cannot order rows. Name a counted field or a "
                    "field that holds one text, number, true or false, or time. A markdown "
                    "field cannot order rows.",
                )
            elif name in names[:position]:
                yield self.refuse(
                    f"sort.{position}", f"'{name}' occurs twice in sort. Name it once."
                )

    def can_group(self, field: spec.Field) -> bool:
        return (
            field.links_to_row(self.records)
            or field.holds_one("time")
            or bool(field.choices and field.holds_one_plain_value)
        )


# The check of a view by ``RecordView.kind``.
VIEW_CHECKS: dict[str, type[ViewCheck]] = {
    "table": TableCheck,
    "calendar": CalendarCheck,
    "chart": ChartCheck,
    "timeline": TimelineCheck,
}
