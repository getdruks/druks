---
title: "Notion"
description: "Connect an internal connection of Notion, and see what its API token reaches."
---

Druks has one Notion service: `notion`. It acts with the API token of one
internal connection of your Notion workspace. It is in an installation when an
enabled app uses it or `[services.notion]` in `druks.toml` turns it on. An App
file imports no package, so turn the service on for App files:

```toml
[services.notion]
enabled = true
```

See [Services of Druks](/configuration#services-of-druks).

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

This step adds a lead to a shared data source once:

```python
from druks.services.notion import Notion
from druks.workflows import Workflow, step


class AddLead(Workflow):
    async def run_multistep(self, data_source_id: str, name: str, email: str) -> None:
        await self.add_lead(data_source_id, name, email)

    @step
    async def add_lead(self, data_source_id: str, name: str, email: str) -> dict:
        notion = await Notion.get_client()
        found = await notion.query_data_source(
            data_source_id,
            {"filter": {"property": "Email", "email": {"equals": email}}},
            filter_properties=["Name", "Email"],
        )
        if found:
            return found[0]
        return await notion.create_page(
            {
                "parent": {"data_source_id": data_source_id},
                "properties": {
                    "Name": {"title": [{"text": {"content": name}}]},
                    "Email": {"email": email},
                },
            }
        )
```

Notion takes no idempotency key. A create that runs again makes a second page,
and an append that runs again adds the blocks again. A step that stops after
Notion made the page runs again, so query for the unique value of the row
before you create the page, as the step above does. Do not set `retries` on a
step that creates a page with no such query.

## Notion in an App file

A step that lists `notion.api_key` in `secrets` holds a placeholder in
`NOTION_API_KEY`. The secrets proxy puts in the token only on requests to
`api.notion.com`. The step sends the version header itself:

```yaml
- name: list_leads
  run: |
    curl -s -X POST https://api.notion.com/v1/data_sources/d9824bdc-8445-4327-be8b-5b47500af6ce/query \
      -H "Authorization: Bearer $NOTION_API_KEY" \
      -H "Notion-Version: 2026-12-01" \
      -H "Content-Type: application/json" \
      -d '{"page_size": 100}'
  secrets: [notion.api_key]
```

The step holds the whole reach of the token. See
[What the API token permits](#what-the-api-token-permits).

## When Notion refuses a request

The client sends a request again only after a 429, because Notion then applied
nothing. It waits the seconds of `Retry-After`, up to three attempts in all. It
sends no other request again, because a 5xx or a timeout on a write can follow
a change that Notion made. See
[Request limits](https://developers.notion.com/reference/request-limits).

Each refusal raises an error from `druks.services.notion`. Its message names
the request, and Notion's status, error code, and message. It holds `status`,
`code`, and `request_id`:

- `NotionNotFoundError`: Notion has no such page, block, or data source for the
  connection. Share it with the connection.
- `NotionValidationError`: Notion refused the body, such as a property that the
  data source does not have.
- `NotionRateLimitError`: Notion answered 429 to each attempt. `retry_after`
  holds the seconds that its last answer asked for.
- `NotionError`, the base of the three: each other refusal, such as a 401 for
  an expired or a wrong token. Then paste the current API token of the
  connection on the card.
