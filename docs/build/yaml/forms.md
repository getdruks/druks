---
title: "Choose inputs for an add form"
sidebarTitle: "Add forms"
---

Druks builds an add form from the title or key and the inputs of `onRecordAdd` workflows. The record needs a workflow. Druks omits the form for records populated by `saves` and for rows nested inside other input rows. See [record actions](/build/yaml/changes).

Short forms open in a dialog. Files, Markdown, multiline lists, rows, sign-ins and [account previews](/build/yaml/service-accounts#preview-each-account) open a full page. If a save fails, the form keeps your entries.

| Value | Field |
| --- | --- |
| `text` or `slug` | A text box. |
| `repository` | A text box that shows `owner/name`. |
| `markdown` | A text editor that formats markdown. |
| `number` | A number box with the limits of the value. |
| `boolean` | A checkbox. |
| `time` | A date and a time, in the time zone of the person. |
| `choices` | A list of choices. |
| `agent` | Choose a public agent by name. The form sends its slug. With `many`, choose several. |
| `user` | A list of accounts with app access. |
| `file` | One file up to 25 MiB. The field starts empty. |
| A record | A list that shows the title of each row and sends its key. |
| `many` with another plain type or `choices` | A text box with one value on each line. |
| Personal connection | A list of your own sign-ins. |
| Installed service account | Choose one account by name or several with `many`. |
| `guest` | No input. Druks identifies the guest. |
| An input with `fields` | A table of rows, with a column for each field. With `many`, "Add row" adds a row up to `maxItems`. With no `many`, the table holds one row at most. An empty cell is null. |

**Connect your service before entering other values.** If the sign-in list is empty, the link under the form opens the service. When you return to the app, reopen the form and select your login. The form loses any values you entered before connecting.
