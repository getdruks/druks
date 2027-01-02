---
title: "Charts, metrics and lists"
---

## Chart

```python
class ChartSeries:
    label: str
    points: list[float | None]

class Chart:
    block: Literal["chart"] = "chart"
    kind: Literal["line", "bar", "area", "pie"] = "line"
    title: str = ""
    categories: list[str] = []
    series: list[ChartSeries] = []
    category_label: str = ""
    value_label: str = ""
```

Give each series a name and one finite number per category, in category order. Pass `None` for a missing reading. The dashboard leaves a gap in the line and writes **Not set** in the table. Use `0` for a measured zero.

```python
ui.Chart(
    kind="pie",
    title="Answers by source",
    categories=["Web", "API", "Mail"],
    series=[ui.ChartSeries(label="Answers", points=[12, 5, 3])],
)
```

A pie takes one series. With two to six categories, a positive total and no negative values, it shows a ring with a table of amounts and shares. More categories give horizontal bars. Negative values or a zero total give bars without percentages.

The dashboard lists the exact values for every chart. One category gives a figure for each series. Seven or more series get separate plots on the same scale.

## Metrics

```python
class Metric:
    label: str
    value: Value
    description: str = ""

class Metrics:
    block: Literal["metrics"] = "metrics"
    title: str = ""
    metrics: list[Metric] = []
```

## Facts

```python
class Fact:
    label: str
    value: Value

class Facts:
    block: Literal["facts"] = "facts"
    title: str = ""
    facts: list[Fact] = []
    missing: list[str] = []
    fill: Link | None = None
```

Use `Facts` for a list of labels and [formatted values](/build/ui/values). Use `Metrics` to highlight figures with optional descriptions.

Pass empty fields’ labels in `missing` in display order. **Not filled in** lists up to six labels below the facts. With more, select the count to see the labels. Set `fill` to a link that opens the editor. It appears only with missing fields.

## Table

```python
class TableColumn:
    label: str
    align: Literal["start", "end"] = "start"

class TableRow:
    cells: list[Value | list[TextValue]] = []
    group: str | TextValue = ""
    detail: str = ""
    key: str = ""

class Table:
    block: Literal["table"] = "table"
    title: str = ""
    columns: list[TableColumn] = []
    rows: list[TableRow] = []
    empty: EmptyState | None = None
    select: str = ""
    actions: list[Action] = []
```

The title shows the row count. **Next** and **Previous** move ten rows at a time.

Give consecutive rows the same `group` for a shared heading. Use a [TextValue](/build/ui/values#textvalue) with a link for a clickable heading.

Every row must have one cell for each column. With no rows the shell shows
`empty`. If the table has a title, the shell shows the title and 0 above
`empty`. With no rows and no `empty`, the shell shows nothing.
A table never scrolls sideways. With six or more value columns, each row shows its title on one line and its values under it, each with its column label. On a narrow screen every table does this.

A cell shows one value with its description or a list of `TextValue` items as chips. Each chip keeps its link and image. Select the count, such as **+2**, to see the rest.

Use `detail` to explain a result or status. The shell shows the detail as Markdown
in a panel to the right of the table. Below 1100 px, the panel goes under the
table. The shell selects the first row with a detail. Click a row or use the button in its first cell to read its detail.

`select` names the argument that takes the selected row keys, as a list of
strings. `actions` run on that list. They cannot collect fields. Set both or
neither. On a table with `select`, each row needs its own `key`.

## List

```python
class List:
    block: Literal["list"] = "list"
    title: str = ""
    items: list[Value] = []
```
