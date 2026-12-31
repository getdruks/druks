---
title: "Field types and limits"
---

Declare `type` on each field. With `choices` or `title: true`, the default is `text`.

| Type | Limit |
| --- | --- |
| `text`, `markdown`, `slug`, `repository` | Choices contain text. |
| [agent](/build/yaml/agent) | A public agent’s slug. Use a single value to select a workflow’s agent. |
| `number`, `boolean`, `time` | No choices. Use a number directly or a timestamp such as `"2026-12-02T10:00:00Z"`. |
| [user](/build/yaml/as-user), [file](/build/yaml/files) | One value. No choices or key. |
| [guest](/build/yaml/guests) | One per record. Druks fills it from the conversation. |
| [approval](/build/yaml/approval) | App records only. No choices, editing, key or list. |
| Record name | A single link holds the target row’s key. A link cannot itself be a key. |
| [Personal sign-in](/build/yaml/sign-ins) | A single sign-in as the row key. An input has no default. Outputs cannot supply a sign-in. |
| [Installed service account](/build/yaml/service-accounts) | One account ID or a list with `many`. No `choices`. |

A `many` field with no items holds `[]`. For [calculated numbers](/build/yaml/metrics), omit `editable`, `key`, `title`, `many`, `choices`, `minimum` and `maximum`.

An input default must satisfy its type, choices and limits. An input matching a field inherits those constraints.

## Output types

A workflow output names a value supplied by a step. Put `value` on a step or instruction output. Omit it from the workflow’s own `outputs`. Druks infers a name-only output from the matching field or typed step output. Supply `type`, `choices`, `fields` or a text `value` to define a type.

A matching field and output must agree on type and `many`. Shared instructions also need consistent choices, limits and nested fields across workflows. Give the instruction an explicit type if inference is ambiguous.

## Linked rows

With a record type, `many` lists child rows. Use one field per child record type on the same owner. Each child row has one owner. Cycles, including self-links, fail validation.

For a child without a key, [a list output replaces every row](/build/yaml/records#update-a-list). In this case the child cannot have editable fields, its own workflow or incoming single-row links. Without a list output, it needs a workflow to write its rows.

See [reserved names](/build/yaml/names) and [sign-in access](/build/yaml/access).
