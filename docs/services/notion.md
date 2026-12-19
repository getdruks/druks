---
title: "Notion"
description: "Connect an internal connection of Notion, and see what its API token reaches."
---

Druks has one Notion service: `notion`. It acts with the API token of one
internal connection of your Notion workspace. It is in an installation when an
enabled app uses it or `[services.notion]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an internal connection

A workspace owner creates the connection in Notion. Older Notion material calls
an internal connection an internal integration.

1. In Notion's
   [Developer portal](https://app.notion.com/developers/connections), create a
   connection with the authentication method **API token**.
2. Keep **Token expiration** at **No expiration**, the default. Notion refuses
   an expired token as it refuses a wrong one. If you choose an expiration,
   paste the new token on the card before the old token expires.
3. On the **Configuration** tab, pick the content capabilities that your apps
   need:
   - **Read content** for `search`, `get_page`, `list_block_children`, and
     `query_data_source`
   - **Update content** for `update_page`
   - **Insert content** for `create_page` and `append_block_children`
4. Share each page and each database that an app uses with the connection. In
   Notion, open it, click **•••** at the top right, then **Add connections**,
   and select the connection. A shared page shares its child pages too.
5. Copy the API token from the **Configuration** tab. Paste it as the API key
   on the Notion card in **Settings → Connections → Services**.

Druks checks the token with
[`GET /v1/users/me`](https://developers.notion.com/reference/get-self), and the
card shows the name of the workspace.

## What the API token permits

The token reaches each page and data source that the workspace shares with the
connection, with each capability of the connection. Druks cannot narrow it for
an app, a step, or a request, because Notion gives no token with less. So
`notion` gives no names for `access`. Give the connection only the capabilities
and the pages that your apps need.

The card expects the token of an internal connection. A personal access token
acts as the person who created it, and so it reaches each page that the person
can open.

A step of an App file that lists `notion.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.notion.com`, so the token never enters the box. The step sends the
`Notion-Version` header itself.

## Start a workflow when a page is added to a database

Druks ships the watcher `notion-new-pages`. A new `druks.toml` from
`druks setup` enables Notion. On an existing installation, add this table if
no app loads Notion, then restart Druks.

```toml
[services.notion]
enabled = true
```

An admin can select the event before anyone connects the Notion card. The
watcher reads each database that the workspace shares with the connection.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Notion**, then **A new page is added to a Notion database**.
4. Add a step. For example, ask an agent to sort a new lead by its title.
5. Save the workflow and restart Druks.
6. [Connect the internal connection](#connect-an-internal-connection) on the
   Notion card. Give it **Read content**, and share each database that the
   workflow watches with it.

For each field of `notion.page_created` that a step reads, the editor adds an
optional input.

| Field | Value |
| --- | --- |
| `page_id` | ID of the page |
| `database_id` | ID of the database of the page, with dashes |
| `title` | Plain text of the title property, whatever its name, or an empty text |
| `url` | URL of the page in Notion |
| `created_by` | ID of the Notion user or bot that created the page |
| `created_at` | Time of creation in UTC, to the minute, such as `2026-12-18T10:31:00.000Z` |

A page that is not in a database starts no run. The event holds no other
property of the page. A step reads the page by its ID, with
[Retrieve a page](https://developers.notion.com/reference/retrieve-a-page).

A new page of each database that the connection reads starts a run. To take
only the pages of one database, filter on `database_id` in the **YAML** tab.
Each workflow can select its own database, and the one watcher serves them all.

```yaml
runs:
  onEvent:
    notion.page_created:
      database_id: 8e2b6f0a-4c1d-4a5e-9b3f-2d7c1e6a9f40
```

### When the watcher delivers pages

Druks polls the Notion card every five minutes, as the default account, while
at least one workflow or app takes the event. With no saved position, the
first successful poll saves a position and gives no page. A page that someone
adds before that poll starts no run. Each later poll gives up to 50 new pages,
in the order of their creation, and the next poll gives the rest.

Notion keeps the time of creation to the minute. So each poll reads the pages
from one minute on, and leaves out the pages that Druks already gave. Druks
gives each page once, also when many pages share a minute. After a poll that
gave each new page that it found, the next poll reads from the minute before
that poll. After a poll that stopped at 50, the next poll reads from the minute
of the last page that it gave.

When Notion refuses a request, for example with a 429 of its
[request limits](https://developers.notion.com/reference/request-limits), Druks
calls `notion.list_new_pages` again, up to two more times. When the third call
fails too, the poll fails and keeps the old position, and the next poll tries
again from it.
Druks saves the new position before it publishes the events. If a subscriber
fails, the next poll skips those events. A manual retry can repeat them. See
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

Each poll lists the data sources of the connection with
[Search](https://developers.notion.com/reference/post-search), and then queries
each data source that it watches. A query reads every page of its results, so
during a large import each poll reads all the rows that Druks did not give yet,
to give 50 of them. Notion allows about three requests a second, and Druks
stops a poll after 60 seconds. With more than about 150 shared data sources, or
an import of tens of thousands of rows, polls can fail again and again, and the
watcher stays at its old position. Share fewer databases with the connection,
or [watch one database](#watch-one-database).
[A query gives at most 10,000 pages](https://developers.notion.com/guides/data-apis/query-large-data-sources).
When more than 10,000 pages of one data source share a minute of creation, for
example in an import, the watcher can skip pages of that data source.

When the workspace shares one more database with the connection, the next poll
reads it from the same minute as the other databases. A page that someone added
to it before that minute starts no run.
[Search can take some time](https://developers.notion.com/reference/search-optimizations-and-limitations)
to show a database that you just created or shared. A page that someone adds to
it in that time can start no run.

### Watch one database

To watch one database for the whole installation, put this Watcher file in
`<DRUKS_DATA_DIR>/manifests/` and restart Druks. It emits the same event, so it
replaces the packaged watcher. It has the name of the packaged watcher, so it
goes on from the saved position.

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

`database` is the ID of the database. In the URL of the database in Notion,
the ID is the 32 characters before `?v=`. Druks takes the ID with or without
dashes. Remove the file and restart Druks to watch each database again.

## Notion in a Python app

`Notion.get_client()`, from `druks.services.notion`, gives the client of the
connection. It makes these calls of the
[Notion API](https://developers.notion.com/reference/intro). Each call sends
Notion's JSON as it is, and returns Notion's answer:

- `search(body=None, *, filter_properties=())`:
  [Search](https://developers.notion.com/reference/post-search)
- `get_page(page_id)`:
  [Retrieve a page](https://developers.notion.com/reference/retrieve-a-page)
- `list_block_children(block_id)`:
  [Retrieve block children](https://developers.notion.com/reference/get-block-children),
  the first level only
- `query_data_source(data_source_id, body=None, *, filter_properties=())`:
  [Query a data source](https://developers.notion.com/reference/query-a-data-source)
- `create_page(body)`:
  [Create a page](https://developers.notion.com/reference/post-page)
- `update_page(page_id, body)`:
  [Update page](https://developers.notion.com/reference/patch-page)
- `append_block_children(block_id, body)`:
  [Append block children](https://developers.notion.com/reference/patch-block-children),
  at most 100 blocks in one call

`search`, `list_block_children`, and `query_data_source` read each page of the
list and return its results in order.

The client sends `Notion-Version: 2026-12-01`. In this version, Search and
Query a data source give only the title property of each page, unless
`filter_properties` names more properties. See the
[upgrade guide](https://developers.notion.com/guides/get-started/upgrade-guide-2026-12-01).

Notion takes no idempotency key. A create that runs again makes a second page,
and an append that runs again adds the blocks again. A step that stops after
Notion made the page runs again, so query the data source for the unique value
of the row before you create the page. Do not set `retries` on a step that
creates a page with no such query.

When Notion refuses a request, the client raises `NotionError`, from
`druks.services.notion`. Its message names the request, and Notion's status,
error code, and message. The client sends each request once, so a 429 of the
[request limits](https://developers.notion.com/reference/request-limits) raises
`NotionError` too. After a 401, for an expired or a wrong token, paste the
current API token of the connection on the card.
