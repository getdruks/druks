---
title: "Notion"
description: "Let each person choose their Notion pages or use one API token for the team."
---

An admin chooses one method in **Settings → Connections → Notion**.

- With a **public connection**, each person signs in and selects the pages
  that Druks can read and change for them.
- With an **internal connection**, the team shares one API token. Each
  member's runs can use the pages that you share with the connection.

The card holds the sign-in client or the shared token. If you change to
the client, Druks deletes the token. If you change to the token, Druks
signs everyone out of Notion. Check your [steps](#read-a-page-in-a-step)
before you change the method.

Druks loads `notion` when an enabled app or a manifest file uses it, or
when `[services.notion]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a public connection

If the card already offers **Connect** under **Your account**, go to
[Sign in to Notion](#sign-in-to-notion). Else an admin registers a public
connection in Notion's
[Developer portal](https://app.notion.com/developers/connections).

1. Set `urls.endpoint` to the address of Druks in your browser. Open
   **Settings → Connections → Notion**. Select **Connect** on a new card
   or **Change** on a card with a shared token. Select
   **Let each person sign in instead**.
2. In the Developer portal, create a public connection. Select **OAuth**
   and allow installation in any workspace. You cannot change the
   installation scope later.
3. Give Notion the redirect address of Druks. For example, if
   `urls.endpoint` is `https://druks.example`, use
   `https://druks.example/api/oauth/callback`.
4. Give the connection **Read content** and **User information with email
   addresses**. To change content, add **Update content**. To add pages
   or blocks, add **Insert content**.
5. Copy the client ID and client secret to the Notion card in Druks.
   Select **Save**.

## Sign in to Notion

1. Open **Settings → Connections → Notion**. Select **Connect** under
   **Your account**.
2. In Notion, select the workspace. Tick the pages that Druks can use.
   Select **Allow access**.
3. Check your name and workspace on the card. Select each app or workflow
   that you allow to run on this sign-in.

To add pages, select **Connect another account** and sign in to the same
workspace. Select the pages in Notion. Druks updates your sign-in for that
workspace. If you select another workspace, Druks keeps a separate sign-in
for it.

In a chat, an agent that lists `notion` can use your sign-in only at
`api.notion.com`. If you have more than one sign-in, the card shows which
one the agent uses. A chat gets no shared API token.

Notion has no scopes, so `notion` gives no names for `access`. Each token has
all the capabilities of the connection on the pages that you select. When Druks creates a page, Notion shows the
connection as its author.

## Connect an internal connection

A workspace owner creates the connection in Notion. Older Notion material calls
an internal connection an internal integration.

1. In Notion's Developer portal, create an internal connection with the
   authentication method **API token**.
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
   on the Notion card in **Settings → Connections**.

Druks checks the token with
[`GET /v1/users/me`](https://developers.notion.com/reference/get-self), and the
card shows the name of the workspace.

### What the API token permits

The token reaches each page and data source that the workspace shares with the
connection. Give the connection only the capabilities and the pages that
your apps need.

The card expects the token of an internal connection. A personal access token
acts as the person who created it, and so it reaches each page that the person
can open.

A step of an App file that lists `notion.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.notion.com`, so the token never enters the box. The step sends the
`Notion-Version` header itself.

## Read a page in a step

`notion.read_page` takes the ID of a page in `page_id`. Give the connection
**Read content**. For a page with people, give
it [User information with email addresses](https://developers.notion.com/reference/capabilities)
too. The step needs no box.

With the **shared token**, share the page with the internal connection.
Omit `access`.

```yaml
- name: read
  call: notion.read_page
  with: {page_id: "{{ record.page_id }}"}
```

With **personal sign-ins**, `owner` is a field of type `user` on the record.
That person selects the page in Notion and allows the app on their sign-in.
The step uses that sign-in, even when someone else starts the run.

```yaml
- name: read
  call: notion.read_page
  actor: owner
  access: [notion]
  with: {page_id: "{{ record.page_id }}"}
```

Use `access: [notion]` without `actor` when the record key or the input of
a [workflow on a sign-in](/manifest-files#a-workflow-on-a-sign-in) has
type `notion`. A call stops if the card holds the other method.

To keep values from either call, add `outputs` beside `with`.

```yaml
outputs:
  - {name: body, type: markdown}
  - {name: is_trashed, type: boolean}
  - {name: stage, type: text, from: properties.Stage, optional: true}
  - {name: due, type: time, from: properties.Due date, optional: true}
```

The call gives `url`, `edited_at`, `is_trashed`, `body` and `properties`.
`body` has one line for each block with rich text. Druks reads each page of
[blocks](https://developers.notion.com/reference/get-block-children) and puts
the children of a block directly after it.

`properties` holds the values by their names on the page. Put the exact name
after `properties.` in `from`. A later step can use the output in a `value`,
such as `"{{ workflow.stage == 'Ready' and not workflow.is_trashed }}"` for a
boolean.

| Property | Value |
| --- | --- |
| Status or select | Name of the option, or null |
| Multi-select | List of option names |
| Title or rich text | Plain text |
| People | List of email addresses. The call fails if Notion gives no email for a person. |
| Relation | List of page IDs |
| Number, checkbox, URL or email | The number, true or false, the URL, or the address |
| Files | List of URLs |
| Date | Start time with an offset, or null. The end of a range is under `<name>_end`, which is null for a date with no end. |

A date with no time starts at midnight in the installation timezone. For a
time, Druks keeps the offset or uses the timezone that Notion gives.

## Read a list in a step

`notion.list_pages` reads each page of a
[data source](https://developers.notion.com/reference/query-a-data-source)
and gives plain values of its properties. This example uses the shared
token. Share the data source with the connection and give it **Read content**.
Give the ID of the data source in
`data_source_id`. In `properties`, map each name that you want in the answer
to the exact name of a property.

```yaml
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
    runs: {onDemand: true}
    steps:
      - name: import
        call: notion.list_pages
        with:
          data_source_id: "{{ record.list }}"
          properties: {name: Name, email: Email, company: Company}
        outputs:
          - {name: contacts, from: pages}
```

The call gives `pages`, with one object for each page. An object has
`page_id`, `url`, and one value for each name of `properties`, as the table of
[Read a page in a step](#read-a-page-in-a-step) gives it for the kind of the
property. A date gives two values: `<name>` and `<name>_end`. Notion leaves out
each page that is archived or in the trash.

An output named like a `many` field that lists a record saves the pages as
rows, by the key of the listed record. Give that record one field for each key
of an object: `page_id`, `url`, each name of `properties`, and `<name>_end` for
each date. Here the key is `page_id`, so a second run adds no row for a page
that has one.

The call fails when a page has a property of a kind that the table does not
list. It also fails when `properties` gives the ID of a property in place of
its name, or a name that the object already has, such as `page_id`.

## Start a workflow when a page is added to a database

Druks ships the watcher `notion-new-pages`. A new `druks.toml` from
`druks setup` enables Notion. On an existing installation, add this table if
no app loads Notion, then restart Druks.

```toml
[services.notion]
enabled = true
```

Both Notion watchers use the same files for either method. With personal
sign-ins, set up the client before you select the event. The editor then
adds an input of type `notion` for the sign-in.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Notion**, then **A new page is added to a Notion database**.
4. Add a step. For example, ask an agent to sort a new lead by its title.
5. Save the workflow. Without [the app server](/deployment#the-app-server),
   restart Druks.
6. With personal sign-ins, [sign in to Notion](#sign-in-to-notion), select
   the databases and allow the workflow. With a shared token, give the
   [internal connection](#connect-an-internal-connection) **Read content**
   and share the databases with it.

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
only the pages of one database, use `when` in the **YAML** tab.
Each workflow can select its own database, and the one watcher serves them all.

```yaml
runs:
  onEvent:
    notion.page_created:
      when: "{{ event.database_id == '8e2b6f0a-4c1d-4a5e-9b3f-2d7c1e6a9f40' }}"
```

### When the watcher delivers pages

Each watcher polls every five minutes while something takes its event.
With a shared token, Druks polls once as the default account. With personal
sign-ins, Druks polls each sign-in that allows an app or workflow that takes
the event. Each sign-in has its own position. Only its owner sees the poll
and the runs of a workflow on that sign-in. Druks skips a workflow that
takes the event directly without an input of type `notion`.

For team pages, one member can select the pages and allow the app.
If the app uses `saves`, everyone who can use the app can read the saved
rows. If the record has exactly one `user` field, Druks fills it with the
person who signed in when the field is empty.

With no saved position, the first successful poll saves a position and gives
no page. A page that someone adds before that poll starts no run. Each later
poll gives up to 50 new pages in the order of their creation. The next poll
gives the rest.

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
`<DRUKS_DATA_DIR>/manifests/`. Then restart Druks, or run
`druks apps install` with [the app server](/deployment#the-app-server). It emits
the same event, so it replaces the watcher of Notion. It has the name of that
watcher, so it goes on from the saved position.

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
dashes. To watch each database again, remove the file. Then restart Druks, or run
`druks apps install` with the app server.

## Start a workflow when a page in a database is edited

Druks ships the watcher `notion-edited-pages` too. Turn on Notion and build the
workflow as in
[Start a workflow when a page is added to a database](#start-a-workflow-when-a-page-is-added-to-a-database),
but select **A page in a Notion database is edited**. The connection needs
**Read content**.

For each field of `notion.page_edited` that a step reads, the editor adds an
optional input.

| Field | Value |
| --- | --- |
| `page_id` | ID of the page |
| `database_id` | ID of the database of the page, with dashes |
| `title` | Plain text of the title property at the poll, whatever its name, or an empty text |
| `url` | URL of the page in Notion |
| `edited_by` | ID of the Notion user or bot that made the last edit |
| `edited_at` | Time of the last edit in UTC, to the minute, such as `2026-12-18T10:31:00.000Z` |

Notion counts the creation of a page as an edit. So a new page gives
`notion.page_edited` as well as `notion.page_created`. As for a new page, a
page that is not in a database starts no run, and the event holds no other
property of the page. To take only the pages of one database, read
`event.database_id` in `when`.

A step that writes to its page, for example with `update_page`, edits the
page. A later poll then gives `notion.page_edited` for that page again, and the
workflow runs again. Write to the page only when it needs the change, so that
the workflow does not start itself again and again. Such an event has the ID of
the bot of the connection in `edited_by`, so a step can tell it from the edit of
a person.

### When the watcher delivers edits

Druks polls every five minutes, as for new pages. With no saved position, the
first successful poll saves a position and gives no page. The next poll gives
the edits from the minute before the first poll on.

Notion keeps the time of an edit to the minute. So each poll reads the edits
from the minute of the saved position up to the minute before the poll, and
that minute becomes the new position. The poll leaves the edits of the minute
before it, and of its own minute, to the next poll. This margin keeps an edit
that a query shows a moment late, or that a clock a little ahead of Notion's
puts before the poll. So the first or the second poll after an edit gives it.

A poll gives each edited page once, in the order of the last edits. It gives
every page that it reads, also when many pages share a minute. Two edits of a
page in one minute give one event with the last text. A page that nobody edits
again gives no more events. Each new edit gives one more event.

A failed poll, its retries, and the saved position work as for new pages. See
[When the watcher delivers pages](#when-the-watcher-delivers-pages). A poll
reads every page that someone edited in its minutes. When an import or a bulk
edit changes thousands of rows, a poll can take more than 60 seconds and fail
again and again. The watcher then stays at its old position.
[A query gives at most 10,000 pages](https://developers.notion.com/guides/data-apis/query-large-data-sources).
When someone edits more than 10,000 pages of one data source in the minutes of
one poll, the watcher skips the edits after the first 10,000.

### Watch one database, or the pages that exist

The `with` of a Watcher file for `notion.list_edited_pages` takes two
arguments:

- `database` is the ID of the one database to watch, as in
  [Watch one database](#watch-one-database).
- `include_existing: true` makes the first poll give each page of the watched
  databases once, from the oldest edit up to the minute before the poll. Later
  polls go on from the saved position. With the default, `false`, the first
  poll gives no page.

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

Put the file in `<DRUKS_DATA_DIR>/manifests/`. Then restart Druks, or run
`druks apps install` with [the app server](/deployment#the-app-server). It emits
the same event, so it replaces the watcher of Notion. `include_existing` acts
only while the watcher has no saved position. This file has a name of its own,
so its first poll has no position and gives the existing pages. With the name
`notion-edited-pages`, the file goes on from the saved position of the watcher
of Notion. The first poll reads each page of the databases, so it is subject to
the 60 seconds and the 10,000 pages above.

## Notion in a Python app

Import `Notion` from `druks.services.notion`. Use `await Notion.get_client()`
for the shared token. For a personal sign-in, pass its
[`Connection`](/writing-an-app#connect-provider-accounts-oauth) to
`await Notion.get_client(connection)`. The client makes these calls of the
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
`druks.services.notion`. After a 401, sign in again or ask an admin to
replace the shared token in **Settings → Connections**. For other errors,
the message names the request and gives Notion's status, error code and
message. The client sends each request once, so a 429 of the
[request limits](https://developers.notion.com/reference/request-limits) raises
`NotionError` too.
