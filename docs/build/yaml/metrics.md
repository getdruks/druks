---
title: "Calculate and display metrics"
sidebarTitle: "Metrics"
---

To show how many leads arrived in the last seven days, put `fields` and `metrics` at the top level of an App file with a `Lead` record.

```yaml
fields:
  - {name: leads, type: number, count: Lead}
  - {name: recent, type: number, count: Lead, days: 7}
metrics:
  - {field: leads, description: "{{ app.recent }} added in the last 7 days"}
```

Druks calculates the numbers from visible rows when you open the page. Find app metrics under **At a glance** on Overview and above record lists and app views. An empty list shows only nonzero metrics below the empty state.

## Calculate a field

Start an app field’s path with a record name. On a record, start with a `many` field to count only its children. For example, on a lead with a list of contacts, add these entries to its `fields`.

```yaml
- {name: calls, type: number, count: contacts, where: {kind: call}}
- {name: minutes, type: number, sum: contacts.minutes, days: 7}
```

A dot follows another list or selects the final field. Starting with a record name always includes all visible rows of that type.

- `count` counts rows or distinct values of a single field. An empty set gives zero.
- `sum`, `max` and `median` need a number. An empty set displays as **None yet** in a metric. Calculated fields can use one another without cycles.
- `days` uses row creation time. Nested rows and their parents need keys so updates preserve that time.
- `where` matches fields on the final record by text, number, boolean or linked key. Use `"{{ record.region }}"` to match a field on the current row. A link can match a link to the same record or membership in a list of those rows.

## Display a metric

On a [row page](/build/yaml/rows), `metrics: [calls, minutes]` highlights numbers, durations and times below the current work. While a question is open, look in **Details** for values outside the question. Other field types keep their usual place.

Name each field once. Override its `label` or add a `description`. App descriptions read `app.<field>`. Row descriptions read `record.<field>` for one text, number, boolean or time. A failed template or an empty substitution leaves the description blank.

Calculated numbers have no database column. Keep them out of actions, events, triggers, workflow inputs, outputs, conditions, questions and step templates.
