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

Without `columns`, Druks shows the title or key, other fields in file order and the workflow state. It omits the image and status fields. Without a title or key, the row shows its record name and ID.

| Column | Display |
| --- | --- |
| `status` | [Current state](/build/yaml/rows#show-the-state). Requires a workflow. |
| Text, number or user | Value or username. A single HTTP or HTTPS address opens as a link. |
| Boolean or time | Yes or No, or the reader’s local date and time. A group for that day shows only the time. |
| File or approval | File link, or approver and time while the approval applies. |
| Record link | Title or key. Opens the linked row if it has a page. |
| List of records | Links to visible rows. Select a count such as **+2** for the rest. |
| Other lists | Comma-separated values. |

A path such as `calls.called_at` shows each distinct visible value in order. To show a total, [count the rows](/build/yaml/metrics).

A one-line `description` follows the [metric template rules](/build/yaml/metrics#display-a-metric). Omit it on `status` and lists of records. The title’s description also appears on the row page and links in **Details**.

Mark one file with `image: true` to show a small picture beside the title. Other file types show an icon.
