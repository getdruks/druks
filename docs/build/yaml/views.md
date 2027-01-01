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
| Calendar | A time field on the row, or a path such as `calls.called_at`. Each visible call gets an entry, even when two calls start together. The [calendar](/build/ui/calendar) uses the reader’s timezone. |
| Timeline | One time field on the row itself. The [timeline](/build/ui/progress#timeline) includes the row title, description, state and other list values. A list shows its 100 newest rows with a time and says how many there are. A parent row’s tab shows them all. |
| Chart | One point per category and series. Druks adds the numbers of rows with the same category. With more than 100 categories, times, numbers and codes keep the last 100. Other categories keep the first 100 in display order. |

## Choose the chart fields

Choose `line`, `area`, `bar` or `pie`. Set `categories` to a single text, choice, number, time, user, service account or linked record field. Times and numbers run from earliest or smallest to latest or largest. Codes with a common prefix of up to five characters sort by their numeric suffix. Other pies show the largest value first. Choices follow the order in the file. Otherwise Druks uses the table sort when it starts with the category, then the first series in descending order for bars or the list order for lines and areas.

List distinct numeric fields in `series`, including [calculated numbers](/build/yaml/metrics). A [pie](/build/ui/data#chart) takes one series. Druks keeps zero and negative values. A missing number leaves the other series intact. A missing name gets its own category at the end.

Below a view, Druks says how many rows it leaves out and names the first eight: rows with no number or no ordered category for a chart, and rows with no time for a calendar or a timeline.
