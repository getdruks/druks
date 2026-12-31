---
title: "Notion · Read a page"
---

Give your workflow a text input named `page_id`. Grant the [Notion connection](/services/notion) **Read content** for that page. For people properties, also grant [User information with email addresses](https://developers.notion.com/reference/capabilities).

This step uses the shared token.

```yaml
steps:
  - name: read
    call: notion.read_page
    with:
      page_id: "{{ workflow.page_id }}"
    outputs:
      - {name: body, type: markdown}
      - {name: is_trashed, type: boolean}
      - {name: stage, type: text, from: properties.Stage, optional: true}
      - {name: due, type: time, from: properties.Due date, optional: true}
```

## Use a personal sign-in

Add `access: [notion]` beside `call` when the [workflow input](/build/yaml/sign-in-events) or [record key](/build/yaml/sign-ins) has type `notion`.

For a record with a `user` field called `owner`, use `actor` as shown below. The owner must select the page and allow the app on their sign-in. The step uses that sign-in even if someone else starts the run.

```yaml
steps:
  - name: read
    call: notion.read_page
    actor: owner
    access: [notion]
    with: {page_id: "{{ record.page_id }}"}
```

## Results

The call gives `url`, `edited_at`, `is_trashed`, `body` and `properties`.
`body` has one line for each block with rich text. Druks reads each page of
[blocks](https://developers.notion.com/reference/get-block-children) and puts
the children of a block directly after it.

`properties` maps each property name to its value. Put the exact name
after `properties.` in `from`. A later step can use the output in a `value`,
such as `"{{ workflow.stage == 'Ready' and not workflow.is_trashed }}"` for a
boolean.

## Property values

| Property | Value |
| --- | --- |
| Status or select | Name of the option, or null |
| Multi-select | List of option names |
| Title or rich text | Plain text |
| People | List of email addresses. The call fails if Notion gives no email for a person. |
| Relation | List of page IDs |
| Number, checkbox, URL or email | A number, true or false, a URL or an email address |
| Files | List of URLs |
| Date | Start time with an offset, or null. `<name>_end` holds the end of a range or null. |

A date with no time starts at midnight in the installation timezone. For a
time, Druks keeps the offset or uses the timezone that Notion gives.

[Import a list of pages](/recipes/notion-list-pages) · [Notion setup](/services/notion)
