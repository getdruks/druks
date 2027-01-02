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

Without `columns`, Druks shows the title, other fields in file order and the status field last. It omits Markdown on rows with pages. When every key is a single code containing a digit and there’s no title field, the first time field leads and the key stays visible. See [how Druks names a row](/build/yaml/rows#name-the-row).

| Column | Display |
| --- | --- |
| `status` | The [status field](/build/yaml/rows#show-the-state), when present. Work in progress and failures appear under the title. |
| Text or user | Text or account name. Web addresses, email addresses and phone numbers open as links. |
| Choice | `in_progress` displays as **In progress**. The stored value stays the same. |
| Number | Thousands separators and two decimal places if the column includes a fraction. A number with more places keeps them. Fields ending in `year`, `number`, `no`, `id`, `code`, `zip` or `postcode` omit separators. |
| Boolean or time | Yes or No, or the reader’s local date and time, such as **Today, 15:26**. Midnight shows the date alone. A group for that day omits the date beside other times. |
| File or approval | File link, or approver and time while the approval applies. |
| Record link | Title or key. Opens the linked row if it has a page. |
| List of records | Links to visible rows. After three, select the count for the rest. |
| Other lists | Individual values in order. |

An empty cell reads **Not set**, an empty list of records **None**, and a pending approval **Not yet**. A path such as `calls.called_at` shows each distinct visible value in order. To show a total, [count the rows](/build/yaml/metrics).

A one-line `description` follows the [metric template rules](/build/yaml/metrics#display-a-metric). Omit it on `status` and lists of records. The title’s description also appears on the row page and links in **Details**.

Mark one file with `image: true` to show a small picture beside the title. A missing picture shows initials. Other file types also get a file link.
