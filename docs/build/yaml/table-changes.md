---
title: "Which table changes can Druks apply?"
sidebarTitle: "Table changes"
---

After Druks and Python app migrations, `druks init-db` compares each enabled App file with the database. It applies the App file changes in one transaction. If a change fails, Druks rolls back those changes.

| Change of the file | What `druks init-db` does |
| --- | --- |
| A new record | Makes its table. |
| A new field | Adds its column. |
| A removed field | Keeps the column and its data. The column can be empty and is not unique. Each run logs the column. |
| A removed record | Keeps the table and its data. Each run logs the table. |
| Another type, such as `number` to `text`, or a plain type to `many` | Refuses the change. Put the old type back, or give the field a new name. |
| An existing link now targets a different record | Refuses the change. Put the old record back, or give the field a new name. |
| A record field that changes between one value and `many` | Keeps the old column, as for a removed field, and adds the new one. |
| `choices`, or a change between `text`, `markdown`, `slug` and `repository` | Changes nothing, because each is a text column. |
| Another `key` field | Moves the unique rule to the new key. |
| The rows of a record get [a page](/build/yaml/rows) | Adds `created_at` and `updated_at`, or makes the kept ones required again. Each row with no time takes the time of the change. |

When the rows do not fit a change, such as a new `key` field on a table with
rows, `druks init-db` changes nothing. The error names the app, the record and
the column. Change the rows, or put the file back.

A record cannot take the name of a subject of an installed Python app. Druks
then does not start, and the error names the file and the record.

[Install the changed file](/operate/install-files).
