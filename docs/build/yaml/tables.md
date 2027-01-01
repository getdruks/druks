---
title: "Group and sort a table"
sidebarTitle: "Group and sort"
---

To group [visits](/build/yaml/views) by day and show the latest first, replace the `table` entry in the record’s `views`.

```yaml
- table: {group: starts_at, sort: [-starts_at, customer]}
```

Use the same options on a [separate table page](/build/yaml/navigation). A list page shows up to 100 rows, ten at a time.

## Group headings

| `group` | Order |
| --- | --- |
| Field with `choices` | Order of the choices |
| Time | One day per group in the reader’s timezone, oldest first. Start `sort` with that field prefixed by `-` to reverse the days. |
| Single record link | Linked title or key. The heading opens the linked row if it has a page. |
| `status` | Questions for you, questions for others, **Failed**, **Working**, **Stopped**, then [idle states](/build/yaml/rows#show-the-state) in choice order or alphabetical order |

Empty values and hidden links come last. Grouping by `status` requires a workflow. It uses the row’s own state. Your questions come first under **Needs you** or **Needs your approval**, longest wait first within each group.

## Order within a group

`sort` applies inside each group or across an ungrouped list. Use each field once. Choose a single text, number, boolean or time, including [calculated numbers](/build/yaml/metrics). Omit Markdown. A minus sign reverses the order. The next field breaks ties.

An ungrouped list puts questions that open on a row first, then failed or stopped work, then parents with children that need attention. The sort applies within those sets. Without `sort`, the first time field orders rows from earliest to latest, with empty times last. Ties use the longest wait and then the newest change.
