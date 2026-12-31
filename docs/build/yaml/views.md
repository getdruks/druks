---
title: "Show a list as a calendar, chart or timeline"
sidebarTitle: "List views"
---

Put `views` on a record to offer several ways to read the same rows. For example, a dispatcher can check the calendar for tomorrow’s visits or compare visit lengths on a chart.

```yaml
apiVersion: druks/v1
kind: App
name: visits
records:
  - name: Visit
    fields:
      - {name: reference, type: text, key: true}
      - {name: customer, type: text}
      - {name: starts_at, type: time, editable: true}
      - {name: minutes, type: number, editable: true}
    views:
      - table: {sort: [starts_at]}
      - calendar: {time: starts_at}
      - chart: {kind: bar, categories: customer, series: [minutes]}
      - timeline: {time: starts_at}
workflows:
  - name: confirm_visit
    record: Visit
    runs: {onRecordAdd: true}
    inputs: [{name: customer}, {name: starts_at}, {name: minutes}]
    steps:
      - {name: confirm, ask: [customer]}
```

[Install the file](/operate/install-files) and add two visits this month. Switch from **List** to **Calendar**. Both visits appear on their local dates.

Use each kind once, one per entry. The first opens by default. A link ending in `?view=timeline` opens **Timeline**. The switch also works on a parent row’s tab. Omit `views` for the default [table](/build/yaml/tables).

| View | What it shows |
| --- | --- |
| Calendar | All entries in the weeks that touch the month, in the reader’s timezone. Use a single time or a path such as `calls.called_at` for each distinct visible time per row. |
| Timeline | One time on the row itself. Empty times disappear. The list shows the latest 100 in chronological order. A tab shows all linked rows with a time. |
| Chart | One point per row per series, sorted by category. Equal categories stay separate. Charts keep the last 100 rows. |

For a chart, choose `line`, `area`, `bar` or `pie`. Use a text, number or time field for `categories`. List distinct numeric fields in `series`, including [calculated numbers](/build/yaml/metrics). Missing numbers exclude a row. A pie takes one series and omits zero and negative values.
