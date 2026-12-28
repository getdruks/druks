---
title: "Notion · Import a list of pages"
---

With a [shared token](/services/notion#connect-an-internal-connection), share a [data source](https://developers.notion.com/reference/query-a-data-source) with the connection. Grant **Read content**. This example uses a contact list with properties named `Name`, `Email` and `Company`.

```yaml
apiVersion: druks/v1
kind: App
name: contact_import
records:
  - name: Board
    fields:
      - {name: list, type: text, key: true}
      - {name: contacts, type: Contact, many: true}
  - name: Contact
    fields:
      - {name: page_id, type: text, key: true}
      - {name: url, type: text}
      - {name: name, type: text}
      - {name: email, type: text}
      - {name: company, type: text}
workflows:
  - name: import_contacts
    record: Board
    runs: {onRecordAdd: true, onDemand: true}
    steps:
      - name: import
        call: notion.list_pages
        with:
          data_source_id: "{{ record.list }}"
          properties: {name: Name, email: Email, company: Company}
        outputs:
          - {name: contacts, from: pages}
```

For personal sign-ins, add `{name: owner, type: user, editable: true}` to `Board.fields`. Set [`actor: owner` and `access: [notion]`](/recipes/notion-read-a-page#use-a-personal-sign-in) on the import step. Choose the owner when adding the board.

1. [Install the app](/operate/install-files) and [restrict access](/operate/teams) before importing contacts.
2. In the Notion database settings, open **Manage data sources**. Open the menu beside the source and select [**Copy data source ID**](https://developers.notion.com/reference/retrieve-a-data-source). The database URL contains a different ID.
3. In Druks, select **Add board** and paste the ID into **List**. Each page becomes a contact. To update matching rows by `page_id`, open the board and [start the workflow](/build/yaml/rows#available-actions) again.

## Map properties

In `properties`, map each output field to the exact property name in Notion. A property ID, an [unsupported type](/recipes/notion-read-a-page#property-values) or a duplicate output name fails the call.

Each row needs `page_id`, `url` and a field for each mapped value. For a date, include `<name>_end` too. Notion omits archived and trashed pages. The [list update](/build/yaml/records#update-a-list) keeps rows that the call omits.
