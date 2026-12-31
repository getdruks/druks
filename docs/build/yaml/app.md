---
title: "Define an App file"
sidebarTitle: "App"
---

Druks creates pages and actions for the records in an App file. Set `kind: App`. Use `name`, `icon` and `description` for the app. A standalone [Workflow file](/build/yaml/workflow) has no app.

| Key | What to specify |
| --- | --- |
| `records` | [Field types](/build/yaml/fields) and [record updates](/build/yaml/records) for each row |
| `workflows` | A name, [start rule](/build/yaml/triggers) and [steps](/build/yaml/steps) for each workflow |
| `instructions` | [Prompts and structured outputs](/build/yaml/instructions) for agent steps |
| `navigation`, `views` | [Pages in the side column](/build/yaml/navigation) and their order |
| `fields`, `metrics` | [Numbers across records](/build/yaml/metrics) |
| `python` | An optional [extension package](/build/yaml/python) |

[Check table changes](/build/yaml/table-changes) before installation.
