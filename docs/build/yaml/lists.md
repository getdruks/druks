---
title: "Choose table columns"
sidebarTitle: "Table columns"
---

Use `columns` on a record to put the most useful facts beside each title. This list shows a logo, a company with a note, and the next call.

```yaml
records:
  - name: Lead
    columns:
      - {field: company, description: "{{ record.note }}"}
      - {field: follow_up_at, label: Next call}
    fields:
      - {name: code, type: slug, key: true}
      - {name: company, title: true, editable: true}
      - {name: logo, type: file, image: true}
      - {name: note, type: text}
      - {name: follow_up_at, type: time}
```

Name each field or path once. Omit Markdown. For a [row page](/build/yaml/rows) without a title, include its key. With a title, Druks shows it in place of the key or adds it first. Put the label and description on the title.

Without `columns`, Druks shows the title or key, other fields in file order and the workflow state. It omits the image and status fields. See [how Druks names a row](/build/yaml/rows#name-the-row).

| Column | Display |
| --- | --- |
| `status` | [Current state](/build/yaml/rows#show-the-state). Requires a workflow. |
| Text or user | Text or account name. Web addresses, email addresses and phone numbers open as links. |
| Choice | `in_progress` displays as **In progress**. The stored value stays the same. |
| Number | Thousands separators and two decimal places if the column includes a fraction. Fields ending in `year`, `number`, `no`, `id`, `code`, `zip` or `postcode` omit separators. |
| Boolean or time | Yes or No, or the reader’s local date and time, such as **Today, 15:26**. Midnight shows the date alone. A group for that day omits the date beside other times. |
| File or approval | File link, or approver and time while the approval applies. |
| Record link | Title or key. Opens the linked row if it has a page. |
| List of records | Links to visible rows. Select a count such as **+2** for the rest. |
| Other lists | Comma-separated values. |

An empty cell reads **Not set**, an empty list of records **None**, and a pending approval **Not yet**. A path such as `calls.called_at` shows each distinct visible value in order. To show a total, [count the rows](/build/yaml/metrics).

A one-line `description` follows the [metric template rules](/build/yaml/metrics#display-a-metric). Omit it on `status` and lists of records. The title’s description also appears on the row page and links in **Details**.

Mark one file with `image: true` to show a small picture beside the title. Other file types show an icon.
