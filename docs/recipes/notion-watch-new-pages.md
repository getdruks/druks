---
title: "Notion · Watch new pages"
---

Use [local Druks](/start/local) or your server. New workflows [require a restart](/operate/install-files#on-druks-cloud).

**Use a test database.** Everyone can see standalone runs with a shared token. Only the owner sees personal runs. [Saved records](/build/yaml/save-event#save-from-a-sign-in) are visible to everyone with app access.

1. As an admin, [configure Notion](/services/notion) with **Read content**.
2. In the [workflow editor](/build/editor), choose **Notion → A new page is added to a Notion database**. Add a **Question** and select **Title** under **Shown with the question**.
3. [Save and load](/operate/install-files). Share the database with the internal connection or [sign in](/services/notion#sign-in-to-notion) and allow the workflow.
4. [Check the first poll](/fix/triggers#check-the-first-poll). Add a page to the database. Check the title in the run under **Studio → Workflows**.

## Event inputs

For personal sign-ins, the editor adds `{name: account, type: notion}` to `inputs`. Without it, the workflow [skips personal events](/build/yaml/sign-in-events).

The editor adds the `notion.page_created` fields your steps use as optional inputs. For other properties, call [`notion.read_page`](/recipes/notion-read-a-page).

| Field | Value |
| --- | --- |
| `page_id` | Page ID |
| `database_id` | Database ID with dashes |
| `title` | Plain text of the title property or an empty string |
| `url` | Notion page URL |
| `created_by` | User or bot ID |
| `created_at` | Creation minute in UTC, such as `2026-12-18T10:31:00.000Z` |

To filter one workflow, enter the database ID with dashes in **YAML**.

```yaml
runs:
  onEvent:
    notion.page_created:
      when: "{{ event.database_id == '8e2b6f0a-4c1d-4a5e-9b3f-2d7c1e6a9f40' }}"
```

## When the watcher delivers pages

`notion-new-pages` polls every five minutes, once per [allowed sign-in or shared key](/build/yaml/watcher#polling-and-delivery). It ignores standalone pages. The first poll saves a starting position. Later polls return up to 50 new pages, oldest first.

Druks tracks IDs within each creation minute to avoid duplicates. After a full batch it resumes from the last page’s minute. Otherwise it checks from one minute before the last poll.

- Newly shared databases use the existing position. Older pages and pages added during a [search delay](https://developers.notion.com/reference/search-optimizations-and-limitations) can be missed.
- Each poll reads all matching rows. Large imports or about 150 shared data sources can hit [request limits](https://developers.notion.com/reference/request-limits) or the 60-second timeout. Share fewer databases.
- If one source adds over [10,000 pages](https://developers.notion.com/guides/data-apis/query-large-data-sources) in a minute, Druks can miss some.

[Poll failures](/build/yaml/poll) · [Retry behavior](/build/yaml/watcher)

## Watch one database

This [Watcher file](/build/yaml/watcher) restricts **all** subscribers. Keep the name to preserve the position. Use the 32 characters before `?v=` in the database URL. Dashes are optional here.

```yaml
apiVersion: druks/v1
kind: Watcher
name: notion-new-pages
watches: notion
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: notion.page_created
  label: A new page is added to a Notion database
  fields: [page_id, database_id, title, url, created_by, created_at]
call: notion.list_new_pages
with:
  database: 8e2b6f0a4c1d4a5e9b3f2d7c1e6a9f40
```

Remove the file and restart Druks to watch all shared databases again.
