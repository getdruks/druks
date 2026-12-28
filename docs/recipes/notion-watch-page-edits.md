---
title: "Notion · Watch page edits"
---

**Creating a page also counts as an edit.** Update a page only when necessary. Each write can trigger another run. Use `edited_by` to identify your bot.

**Use a test database.** Everyone can see standalone runs with a shared token. Personal runs need a [Notion sign-in input](/recipes/notion-watch-new-pages#event-inputs).

1. As an admin, [configure Notion](/services/notion) with **Read content**. In the [workflow editor](/build/editor), choose **Notion → A page in a Notion database is edited**.
2. Add a **Question**. Under **Shown with the question**, select **Title**.
3. [Save and load](/operate/install-files). Share the database with the internal connection or [sign in](/services/notion#sign-in-to-notion) and allow this workflow.
4. [Check the first poll](/fix/triggers#check-the-first-poll). Edit a page title. Check the new title in the run under **Studio → Workflows**.

Standalone pages do not trigger this workflow. To filter by database, copy only the [`when` condition](/recipes/notion-watch-new-pages) under `notion.page_edited`.

The editor adds optional inputs for the event fields your steps use.

| Field | Value |
| --- | --- |
| `page_id` | Page ID |
| `database_id` | Database ID with dashes |
| `title` | Plain text title at poll time or an empty string |
| `url` | Notion page URL |
| `edited_by` | ID of the last user or bot to edit the page |
| `edited_at` | Last edit minute in UTC, such as `2026-12-18T10:31:00.000Z` |

## When the watcher delivers edits

`notion-edited-pages` polls every five minutes. The first poll saves a position. Later polls return each changed page once, in order of last edit, with its latest title.

Notion records edits to the minute. Druks leaves the current and previous minute for the next poll. Most edits appear within two polls.

Bulk edits can exceed the [60-second timeout](/build/yaml/poll). Druks skips edits beyond [10,000 pages per query](https://developers.notion.com/guides/data-apis/query-large-data-sources) in each source.

## Include existing pages

This [Watcher file](/build/yaml/watcher) replaces the built-in watcher for **all** subscribers. Set `database` to the [database ID](/recipes/notion-watch-new-pages#watch-one-database) or omit it for every shared database.

```yaml
apiVersion: druks/v1
kind: Watcher
name: notion-edited-leads
watches: notion
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: notion.page_edited
  label: A page in a Notion database is edited
  fields:
    - page_id
    - database_id
    - title
    - url
    - edited_by
    - {name: edited_at, type: time}
call: notion.list_edited_pages
with:
  database: 8e2b6f0a4c1d4a5e9b3f2d7c1e6a9f40
  include_existing: true
```

With a new name and `include_existing: true`, the first poll returns existing pages, oldest edit first, within the same limits. The default is false. Keeping the original name resumes the saved position and ignores `include_existing`.
