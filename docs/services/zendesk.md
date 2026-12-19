---
title: "Zendesk"
description: "Connect an OAuth client of your Zendesk account, and see what its grant reaches."
---

Druks has one Zendesk service: `zendesk`. It acts as one user of your Zendesk
account, through an OAuth client of the account. It is in an installation when
an enabled app uses it or `[services.zendesk]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

Zendesk is removing API tokens. Since October 27, 2026, nobody can create an
API token, and on April 30, 2027, Zendesk turns off each API token that is
left. See
[the announcement of Zendesk](https://support.zendesk.com/hc/en-us/articles/10851263566234).
So the card takes an OAuth client, not an email and an API token.

## Connect an OAuth client

A Zendesk admin creates the OAuth client. See
[Migrating from API tokens to OAuth access tokens](https://developer.zendesk.com/documentation/authentication/oauth-migration/).

1. In Zendesk's Admin Center, open **Apps and integrations → APIs → OAuth
   clients**, and add a client.
2. Choose the client kind **Confidential**, and add the redirect URL
   `https://<dashboard-host>/api/oauth/callback`.
3. Leave **Allowed scopes** empty, or give the client `read` and
   `tickets:write`. Zendesk refuses the install when the allowed scopes leave
   out one of them.
4. Save the client, and copy its **Secret**. Zendesk shows the secret one time.
5. On the Zendesk card in **Settings → Connections → Services**, paste the
   subdomain of the account, such as `acme` for `https://acme.zendesk.com`, the
   **Identifier** of the client as the client ID, and its **Secret** as the
   client secret.
6. Click **Install** on the card. In the browser, sign in to Zendesk as the
   user that Druks acts as, and allow the access.

The card takes only the subdomain: lowercase letters, digits, and hyphens. Each
call of Druks goes to `https://<subdomain>.zendesk.com`. After the install,
Druks reads the user with
[`GET /api/v2/users/me`](https://developer.zendesk.com/api-reference/ticketing/users/users/#show-self),
and the card shows the name, the email, and the role of the user.

Zendesk gives an access token for 30 minutes and a refresh token for 30 days,
by default. Druks refreshes the access token when a call needs it, and each
refresh gives a new refresh token. When Zendesk refuses a refresh with
`invalid_grant`, Druks ends the grant. Then click **Install** on the card
again. An OAuth client that Zendesk made before April 30, 2026, gives an access
token that does not expire, and Druks keeps it. See
[OAuth Tokens for Grant Types](https://developer.zendesk.com/api-reference/ticketing/oauth/grant_type_tokens/).
**Disconnect** on the card ends the grant in Druks, not in Zendesk.

## Start a workflow when a ticket arrives

Druks ships the watcher `zendesk-new-tickets`. A new `druks.toml` from
`druks setup` enables Zendesk. On an existing installation, add this table if
no app loads Zendesk, then restart Druks.

```toml
[services.zendesk]
enabled = true
```

An admin can select the event before anyone installs the card. To start runs,
[connect the OAuth client](#connect-an-oauth-client), and install the card as
a Zendesk admin. The watcher reads the
[incremental ticket export](https://developer.zendesk.com/api-reference/ticketing/ticket-management/incremental_exports/#incremental-ticket-export-cursor-based),
and only an admin can read it. When the user of the install is not an admin,
Zendesk refuses each poll with HTTP 403.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Zendesk**, then **A new ticket arrives**.
4. Add a step. For example, ask an agent to classify the ticket from its
   subject.
5. Save the workflow and restart Druks.

The workflow needs no sign-in. For each field of `zendesk.ticket_created` that
a step reads, the editor adds an optional input.

| Field | Value |
| --- | --- |
| `ticket_id` | Zendesk ticket ID, as text |
| `subject` | Subject of the ticket |
| `requester` | Zendesk user ID of the requester, as text |
| `priority` | `urgent`, `high`, `normal`, `low`, or null |
| `status` | Status of the ticket when the watcher read it, such as `new` or `open` |
| `url` | Page of the ticket for agents: `https://<subdomain>.zendesk.com/agent/tickets/<ticket_id>` |
| `created_at` | Time when Zendesk created the ticket, such as `2026-12-18T09:05:02Z` |

To start runs only for urgent tickets, use the **YAML** tab.

```yaml
runs:
  onEvent:
    zendesk.ticket_created:
      priority: urgent
```

### When the watcher delivers tickets

Druks polls the card every five minutes when a workflow or an app takes the
event. With no saved position, the first poll records its time, and a ticket
that Zendesk created before that time starts no run. Each later poll gives up
to 50 new tickets, in the order of the export. Druks keeps the rest in order
for the next polls. When nothing takes the event for a while, the next poll
goes on from the saved position, so the tickets created in the meantime arrive
too.

The export lists each ticket that changed, at its last change. A poll reads at
most three pages of up to 1,000 tickets, because Zendesk takes 10 requests of
its incremental exports in a minute, and the other clients of the account
share them. So after a change of many tickets at once, new tickets can arrive
some polls later.

The watcher gives a new ticket once. A later comment, or a change of the status
or of another field, gives nothing. A ticket that somebody deleted before the
watcher read it arrives too. The export leaves out the last minute, so a poll
does not see a ticket that changed in that minute. A ticket that changes before
each poll, such as a conversation of messaging, arrives when its changes stop.
The watcher can miss a ticket only when no poll gets it in the hour after its
creation.

When Zendesk refuses the saved cursor of the export with HTTP 4xx, other than
401, 403, and 429, the watcher takes the cursor as lost. It gives the tickets
that it kept and goes on from now. It misses the tickets that it did not read
yet. HTTP 401, 403, 429, and 5xx fail the poll, and the watcher keeps its
position.

The position keeps the ID of each new ticket for at least an hour. It forgets
an ID only when a poll reads to the end of the export. When Zendesk gets more
than 50 new tickets, or changes more than 3,000 tickets, in five minutes for a
long time, no poll reads to the end, and the position grows. When it holds
10,000 tickets, each poll fails and keeps it. To go on from now, put a
local Watcher file that emits `zendesk.ticket_created` under a new `name` in
`<DRUKS_DATA_DIR>/manifests/`, and restart Druks. A watcher with a new name has
no saved position.

Druks saves the new position before it publishes events. If a subscriber
fails, the next poll skips those events. A manual retry can repeat them.
See [A Watcher file](/manifest-files#a-watcher-file).

## What the grant permits

The grant acts as the Zendesk user who allowed the install. It reaches each
ticket that the role of that user reaches, and Zendesk shows that user as the
author of each change. To limit what Druks reaches, install as an agent whose
role reaches only those tickets. The
[watcher](#start-a-workflow-when-a-ticket-arrives) then fails, because only an
admin can read the export that it reads.

Druks asks for the scopes `read` and `tickets:write`. A search needs `read`,
which reads each record that the user can read, not only tickets.
`tickets:write` creates and changes tickets. Druks cannot narrow the grant for
an app, a step, or a request. So `zendesk` gives no names for `access`.

A step of an App file that lists `zendesk.access_token` in `secrets` holds the
whole reach of the grant. The secrets proxy puts in the access token only on
requests to the subdomain of the card under `zendesk.com`, such as
`acme.zendesk.com`, so the token never enters the box. The step sends the token
as `-H "Authorization: Bearer $ZENDESK_ACCESS_TOKEN"`.

## Zendesk in a Python app

`Zendesk.get_client()`, from `druks.services.zendesk`, gives the client of the
grant. It makes these calls of the
[Ticketing API](https://developer.zendesk.com/api-reference/ticketing/introduction/).
Each call sends Zendesk's JSON as it is, and returns Zendesk's answer:

- `search_tickets(query)`:
  [Export Search Results](https://developer.zendesk.com/api-reference/ticketing/ticket-management/search/#export-search-results),
  with `filter[type]` set to `ticket`
- `get_ticket(ticket_id)`:
  [Show Ticket](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#show-ticket)
- `list_comments(ticket_id)`:
  [List Comments](https://developer.zendesk.com/api-reference/ticketing/tickets/ticket_comments/#list-comments)
- `get_ticket_changes(*, cursor=None, start_time=None)`:
  [Incremental Ticket Export, Cursor Based](https://developer.zendesk.com/api-reference/ticketing/ticket-management/incremental_exports/#incremental-ticket-export-cursor-based)
- `create_ticket(body, *, idempotency_key)`:
  [Create Ticket](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#create-ticket)
- `update_ticket(ticket_id, body, *, updated_stamp="")`:
  [Update Ticket](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#update-ticket)

`search_tickets` takes a query of Zendesk's search, such as
`status:open requester:ana@example.com`. It returns each ticket that the search
finds, in the order that Zendesk created them. Zendesk finds a new ticket only
some minutes after it is created. `list_comments` returns each comment of the
ticket, oldest first. Both read each page of the answer. For the next page,
the client sends the cursor of the last page to the host of the account. It
does not follow an address that an answer names. Zendesk keeps the cursor of a
search for one hour.

`get_ticket_changes` returns one page of the export. Give it `start_time`, in
Unix seconds, for the first page, and the `after_cursor` of a page as `cursor`
for the next page. Only an admin can read the export.

`list_new_tickets(position)` is the call that
[the watcher](#start-a-workflow-when-a-ticket-arrives) makes, as
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client)
says. It reads the export with `get_ticket_changes`, and returns a new position
and the fields of `zendesk.ticket_created` for each new ticket. With no
position, it returns the position of now and no ticket.

A `comment` in the body of `create_ticket` or `update_ticket` must say
`public`: `false` for an internal note, which only agents see, and `true` for a
reply to the requester. A comment without `public` gets the `public` of the
first comment of the ticket, so the client refuses it with `ValueError`, and
sends nothing.

With `updated_stamp`, the `updated_at` of the ticket as `get_ticket` gave it,
`update_ticket` sends a safe update. Zendesk then refuses the update with HTTP
409 `UpdateConflict` when somebody changed the ticket since. Read the ticket
again before you update it again. See
[Protecting against ticket update collisions](https://developer.zendesk.com/documentation/ticketing/managing-tickets/creating-and-updating-tickets/#protecting-against-ticket-update-collisions).

Zendesk creates one ticket for each `idempotency_key` in two hours. A create
that runs again with the same key and the same body gets the answer of the
first create, and Zendesk creates nothing. The same key with another body
raises `ZendeskError` with HTTP 400 `IdempotentRequestError`. So give the same
key each time that a step creates the same ticket, such as a key made from the
id of the record that the ticket is for. After two hours, the same key creates
a ticket again. See
[Idempotency](https://developer.zendesk.com/api-reference/ticketing/introduction/#idempotency).

Zendesk documents no idempotency key for an update. An update that runs again
adds its comment again. So update in a step of its own with no `retries`, and
give it the `updated_at` that an earlier step read. When the step runs again
after Zendesk took the update, Zendesk refuses it with HTTP 409, because the
first update changed the ticket.

When Zendesk refuses a request, the client raises `ZendeskError`, from
`druks.services.zendesk`. Its message names the request, the HTTP status, and
Zendesk's error: its name, its description, and the problem of each field. Its
`status_code` holds the HTTP status of Zendesk's answer, such as 404.
Zendesk refuses a call that the role of the user does not permit with HTTP
403. The client sends each request once, so a 429 of the
[rate limits](https://developer.zendesk.com/api-reference/introduction/rate-limits/)
raises `ZendeskError` too. Zendesk takes at most 30 updates of one ticket by
one user in 10 minutes, and 100 searches in a minute for each account.

`list_new_tickets` raises nothing when Zendesk refuses its saved cursor with
HTTP 4xx, other than 401, 403, and 429. It goes on from now, as
[When the watcher delivers tickets](#when-the-watcher-delivers-tickets) says.
It raises `ZendeskError` when its position holds 10,000 tickets, before it
sends a request. That error has no status, and its `status_code` is `None`.
