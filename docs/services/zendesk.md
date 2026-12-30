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
5. On the Zendesk card in **Settings → Connections**, paste the
   subdomain of the account, such as `acme` for `https://acme.zendesk.com`, the
   **Identifier** of the client as the client ID, and its **Secret** as the
   client secret.
6. Select **Continue to Zendesk**. In the browser, sign in to Zendesk as the
   user that Druks acts as, and allow the access.

The card takes only the subdomain: lowercase letters, digits, and hyphens. Each
call of Druks goes to `https://<subdomain>.zendesk.com`. After the install,
Druks reads the user with
[`GET /api/v2/users/me`](https://developer.zendesk.com/api-reference/ticketing/users/users/#show-self),
and the card shows the name, the email, and the role of the user.

Zendesk gives an access token for 30 minutes and a refresh token for 30 days,
by default. Druks refreshes the access token when a call needs it, and each
refresh gives a new refresh token. When Zendesk refuses a refresh with
`invalid_grant`, Druks ends the grant. Then select **Reconnect**. An OAuth client that Zendesk made before April 30, 2026, gives an access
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
the Zendesk user whose tickets start runs. The watcher reads
[List Tickets](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#list-tickets),
which gives an agent only the tickets that the agent can reach.

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Zendesk**, then **A new ticket arrives**.
4. Add a step. For example, ask an agent to classify the ticket from its
   subject.
5. Save the workflow. Without [the app server](/deployment#the-app-server),
   restart Druks.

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
      when: "{{ event.priority == 'urgent' }}"
```

### When the watcher delivers tickets

Druks polls the card every five minutes when a workflow or an app takes the
event. With no saved position, the first poll records the ID of the newest
ticket, and a ticket that Zendesk created before it starts no run. Zendesk
numbers its tickets in the order that it creates them, so a ticket with a
higher ID is new. Each later poll gives up to 50 new tickets, oldest first, and
the next polls give the rest. When nothing takes the event for a while, the
next poll goes on from the saved position, so the tickets created in the
meantime arrive too.

The watcher gives a new ticket once. A later comment, or a change of the status
or of another field, gives nothing. A ticket that somebody deleted before the
watcher read it gives nothing either. The watcher reads the tickets of each
support type, so a ticket that only an AI agent handles arrives too.

A poll reads the newest 1,000 tickets at most. When Zendesk holds more new
tickets than that, the watcher misses the oldest of them.

HTTP 401, 403, 429, and 5xx fail the poll, and the watcher keeps its position.

Druks saves the new position before it publishes events. If a subscriber
fails, the next poll skips those events. A manual retry can repeat them.
See [A Watcher file](/manifest-files#a-watcher-file).

## What the grant permits

The grant acts as the Zendesk user who allowed the install. It reaches each
ticket that the role of that user reaches, and Zendesk shows that user as the
author of each change. To limit what Druks reaches, install as an agent whose
role reaches only those tickets. The
[watcher](#start-a-workflow-when-a-ticket-arrives) then gives only those
tickets.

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

`list_new_tickets(position)` is the call that
[the watcher](#start-a-workflow-when-a-ticket-arrives) makes, as
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client)
says. It reads
[List Tickets](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#list-tickets),
newest first, and returns a new position and the fields of
`zendesk.ticket_created` for each new ticket. With no position, it returns the
position of the newest ticket and no ticket.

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
