---
title: "Template expressions"
---

Step templates read stored `record` fields, `workflow` inputs and earlier outputs. A review can also supply [`workflow.answers`](/build/yaml/approval) and [`workflow.note`](/build/yaml/revisions). See [script inputs](/build/yaml/scripts) for the data structure.

## Times

Druks supplies two timestamps in the run account’s time zone.

- `workflow.started_at` is the original start time. Replay and retry keep it.
- `workflow.since` is the start time of the last successful run of this workflow on the same row. It is empty on the first run and for workflows without records.

In each template, `now` is the time in UTC when Druks reads the template. Within an attempt, `when`, `where`, `with` and each `value` read the same time.
`until` reads the time after Druks writes the outputs. A replay keeps the time
when Druks reuses the checkpoint that read it. Compare a `time` field, input
or output directly with `now` on either side. To compare two fields, put one
in `time(...)`, as in `{{ time(record.starts_at) < record.ends_at }}`. The
function `time(text)` reads ISO 8601 text. A time with no offset is UTC.

Add or subtract a `duration` in `days`, `hours`, `minutes` or `seconds`.
Use `min` for the earlier time and `max` for the later one. For example,
`{{ [record.planned_at, now + duration(minutes=2)] | max }}` gives a time
at least two minutes after the step starts.

## Compute an output

Druks evaluates a step’s `value` before it starts a sandbox. Its own step results are unavailable and `workspace` is empty. A `value` on an [instruction output](/build/yaml/instructions) runs after the agent answers.

Set `value` to a template string or a list of maps. A string without an explicit type defaults to `text`.

```yaml
steps:
  - name: total
    outputs:
      - {name: price, type: text, value: "{{ workflow.amount }} {{ workflow.currency | upper }}"}
      - {name: stars, type: number, value: "{{ workflow.amount }}"}
      - {name: labels, type: text, many: true, value: "{{ workflow.tags }}"}
```

- For `number`, `boolean`, `time`, `many` and outputs with `fields`, Druks keeps the expression’s type. It also converts strings such as `"12"` to their native value. Here `stars` is a number and `labels` is a list.
- Other types use the rendered text. Missing or null values give an empty string.

## Build a list of rows

Suppose a `plans` field lists `Plan` rows. The output inherits its type and `many` setting from the field.

```yaml
outputs:
  - name: plans
    value:
      - code: "{{ workflow.code }}"
        summary: "{{ workflow.summary }}"
```

Each map supplies one row. Keys must name `Plan` fields. Druks evaluates each template against the field type and keeps literal numbers and booleans. Use one template for a list within a row. Empty lists and empty maps fail validation.

A value of the wrong type fails the workflow. The error names the step and output. A missing, null or empty string also fails a required output.

Within a map, Druks omits empty fields when it [updates matching rows](/build/yaml/records#update-a-list). For example, an empty `summary` keeps the previous summary for a known `code`. A new plan gets an empty summary.
