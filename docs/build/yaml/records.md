---
title: "Read and write records"
---

A step writes an output to the field with the same name when the value differs from what the step read. An explicit null clears a scalar value. A link takes a row key and a [file](/build/yaml/files) takes a sandbox path.

Each `repeat` attempt writes separately. Druks saves fields and nested rows together and records the changes in the feed. A `uses` step reads only its inputs, so it writes every answer.

## Update a list

| Output for a `many` record field | Result |
| --- | --- |
| Omitted or null | Keep all rows unless a [revision](/build/yaml/revisions#what-survives-a-revision) clears a previous result |
| Rows with keys | Update changed fields and add new keys. Keep other rows and omitted fields. A duplicate key fails the run. |
| Rows without a key field | Replace the list. Omitted fields become empty. |

Keys are unique per owner. The same rules apply to nested lists. Omit [guest fields](/build/yaml/guests) from row outputs. A script may preserve or clear an approval. Only a person can grant one.

For example, assume `team` had no summary when the step began.

```json
{"plans": [{"code": "team", "summary": null, "tier": "enterprise"}]}
```

Only the change to `tier` counts. A concurrent update to `summary` survives.

## Remove rows

**Removal stops active runs for matching rows and their children.** Use `where` to test each `row` in the list. This step removes plans in the selected tier that have no summary.

```yaml
steps:
  - name: drop_plans
    remove: plans
    where: "{{ not row.summary and row.tier == workflow.tier }}"
```

The database deletes the rows in one transaction. An absent row has no effect. Watch the owner or its list with [onRecordChange](/build/yaml/record-change).

## Database representation

Each record maps to `<app>_<record>` in snake case. A record with a page uses `StoredSubject`. Others use `Model`. In Python use the table, for example `insert(Peer.__table__).values(repo=...)`. Keys and `many` columns are required. Other field columns accept null.

| Field | Column |
| --- | --- |
| `text`, `markdown`, `slug`, `repository` | Text. `choices` add no constraint. |
| `number` | A number. [Calculated fields](/build/yaml/metrics) have no column. |
| `boolean` | True or false. |
| `time` | A time in UTC. |
| `user` | The account ID. Actions and steps read and write the username. |
| `file` | A [stored file ID](/build/yaml/files). |
| `approval` | JSON with the approver’s username, the time and the [values shown for approval](/build/yaml/approval). |
| A record | The id of one row of that record. |
| `guest` | A phone number, sender ID or null. |
| A service | A [personal sign-in ID](/build/yaml/sign-ins) or [installed account ID](/build/yaml/service-accounts). |
| `agent` | Text containing a public agent’s slug. |
| `many` with a plain type | A JSON list. An empty field holds `[]`. Python converts stored UTC timestamps back to time values. |
| `many` with a record | The child table has a `_<record>_id` column for each possible parent type. Each child row points to one parent. |
