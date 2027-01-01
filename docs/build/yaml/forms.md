---
title: "Choose inputs for an add form"
sidebarTitle: "Add forms"
---

Druks builds an add form from the title or key and the inputs of `onRecordAdd` workflows. The record needs a workflow. Druks omits the form for records populated by `saves` and for rows nested inside other input rows. See [record actions](/build/yaml/changes).

A form opens in a dialog over the list. A form with more than ten inputs, Markdown, rows or [account previews](/build/yaml/service-accounts#preview-each-account) opens a full page. If a save fails, the form keeps your entries and marks each field to correct. Before you leave a form with entries, Druks asks whether to discard them.

| Value | Field |
| --- | --- |
| `text` or `slug` | A text box. |
| `repository` | A text box that shows `owner/name`. |
| `markdown` | A text editor that formats markdown. |
| `number` | A number box with the limits of the value. Whole-number limits at most nine apart give one button for each number. |
| `boolean` | A checkbox. |
| `time` | A written date and 24-hour time, such as `7 Jan 2027, 09:00`, in the time zone of the person. |
| `choices` | A list of choices. Two to four short choices give one button for each. |
| `agent` | Choose a public agent by name. The form sends its slug. With `many`, choose several. |
| `user` | A list of accounts with app access. |
| `file` | One file up to 25 MiB. The field starts empty. |
| A record | A list that shows the title of each row and sends its key. |
| `many` with `choices` | A check box for each choice. |
| `many` with another plain type | One entry for each value, with **Add** for the next one, up to `maxItems`. Long text values take a text box with one value on each line. |
| Personal connection | A list of your own sign-ins. |
| Installed service account | Choose one account by name or several with `many`. |
| `guest` | No input. Druks identifies the guest. |
| An input with `fields` | A table of rows, with a column for each field. With `many`, "Add row" adds a row up to `maxItems`. With no `many`, the table holds one row at most. An empty cell is null. |

**Connect your service before entering other values.** If the sign-in list is empty, the field says **Not connected** and its link opens the service. When you return to the app, reopen the form and select your login. The form loses any values you entered before connecting.
