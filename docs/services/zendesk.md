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

## What the grant permits

The grant acts as the Zendesk user who allowed the install. It reaches each
ticket that the role of that user reaches, and Zendesk shows that user as the
author of each change. To limit what Druks reaches, install as an agent whose
role reaches only those tickets.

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
Zendesk's error: its name, its description, and the problem of each field.
Zendesk refuses a call that the role of the user does not permit with HTTP
403. The client sends each request once, so a 429 of the
[rate limits](https://developer.zendesk.com/api-reference/introduction/rate-limits/)
raises `ZendeskError` too. Zendesk takes at most 30 updates of one ticket by
one user in 10 minutes, and 100 searches in a minute for each account.
