---
title: "Text fallback"
---

Use `to_markdown()` to get a block or value as text. Druks saves this text with an approval’s blocks for channels that cannot display them.

`GateControls` has no text form. Only [reviews](/build/python/gates#request-an-in-app-review) give actions and forms a text form.

| Block or value | Text form |
| --- | --- |
| `Text`, `Markdown` | The text as written. |
| `Quote`, `Callout` | A block quote. The title of a callout is in bold. |
| `Divider` | A rule. |
| `Section`, `Card`, `Cards`, `Stack`, `Columns` | The blocks inside, in order. A title becomes a heading. |
| `Facts`, `Metrics` | A list: each label in bold, then its value. |
| `List` | A list. |
| `Table` | A Markdown table. The details follow in row order. Each detail names its row. |
| `Chart` | A markdown table of its numbers: a row for each category and a column for each series. |
| `Progress` | A list of its steps with the status of each. Without steps: the share as text, or that it still runs. |
| `Timeline`, `Calendar` | Items with times, oldest first. |
| `SubjectActivity` | Timed entries, newest first. An answer’s note appears as a quote. |
| `Link` | A link to the page on the dashboard, or to the outside address. |
| `Image`, `Video`, `ImageGallery`, `Files` | A link to each image, video or file. |
| `EmptyState` | The title and the description. |
| `TextValue`, `StatusValue` | The words. A value with a link is a link. |
| `NumberValue` | The number with its unit. |
| `TimeValue` | The time in UTC. |
| `SubjectStatus` | The word that the dashboard shows. |
| `ControlsValue` | Its links. In a review's context, its actions too. |

## Links

A link with an HTTP or HTTPS address keeps its destination. Other schemes, including `data:`, show only the label. Druks escapes brackets and encodes spaces and parentheses.

A page or subject link needs an app to resolve it. Calling `to_markdown()` on its own shows the label. In a review, Druks resolves the app’s page and arguments under `urls.endpoint`.
Subject links open the app’s decision page or the subject page. Relative file links also use the endpoint. Without an endpoint, readers see labels.

## Actions and forms

In a review, an action label links to the run page. This also applies to selectable tables, `Cards.drop` and actions in controls. A form shows its title, description and links for each action. [Slack](/build/channels/slack-actions) and [Teams](/build/channels/teams) can also display inputs and buttons directly. They omit read-only `Fact` entries from the form.

Outside a review, `Action` and `Form` raise `NoTextFormError`. A [status report](/build/channels/status) rejects both at any depth. Both reviews and reports reject `GateControls`.
