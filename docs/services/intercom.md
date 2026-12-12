---
title: "Intercom"
description: "Connect an app of your Intercom workspace, and see what its access token reaches."
---

Druks has one Intercom service: `intercom`. It acts with the access token of one
app of your Intercom workspace. It is in an installation when an enabled app
uses it or `[services.intercom]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an Intercom app

A teammate of the workspace creates the app in Intercom.

1. In Intercom's
   [Developer Hub](https://app.intercom.com/a/apps/_/developer-hub), under
   **Your apps**, click **New app**. Name the app, and pick your workspace.
   Intercom installs the app in that workspace.
2. On the **Authentication** page of the app, give the access token only the
   permissions that your apps need:
   - **Read one admin** for the check of the card
   - **Read conversations** for `search_conversations` and `get_conversation`
   - **Read one user and one company** for `get_contact`
   - **Write conversations** for `reply`. Add it only when an app replies to
     conversations or adds notes.
3. Copy the access token from the **Authentication** page. Paste it as the API
   key on the Intercom card in **Settings → Connections → Services**.

Druks checks the token with
[`GET /me`](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/admins/identifyadmin),
and the card shows the name and the region of the workspace.

## The region of the workspace

Intercom hosts a workspace in the US, in Europe, or in Australia. Druks sends
each request to `api.intercom.io`, the host of the US region. Intercom tries to
route a request on that host to the region of the workspace. See
[Regional hosting](https://developers.intercom.com/docs/build-an-integration/learn-more/rest-apis).
Druks sends no request to `api.eu.intercom.io` or `api.au.intercom.io`. A
service of Druks has one host, and the secrets proxy puts in the token only on
requests to that host.

## What the access token permits

The token acts with each permission of the app. It reaches each conversation
that one teammate can open: the teammate who installed the app, or who last
regenerated its access token. Intercom refuses a call on another conversation
with HTTP 403 `token_unauthorized`, and a search does not find it. Druks cannot
narrow the token for an app, a step, or a request, because Intercom gives no
token with less. So `intercom` gives no names for `access`. Give the access
token only the permissions that your apps need.

A step of an App file that lists `intercom.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to `api.intercom.io`, so the token never enters the box. The step sends the
`Intercom-Version` header itself.

## Intercom in a Python app

`Intercom.get_client()`, from `druks.services.intercom`, gives the client of
the app. It makes these calls of the
[Intercom API](https://developers.intercom.com/docs/references/rest-api/api.intercom.io).
Each call sends Intercom's JSON as it is, and returns Intercom's answer:

- `search_conversations(body)`:
  [Search conversations](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations/searchconversations)
- `get_conversation(conversation_id, params=None)`:
  [Retrieve a conversation](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations/retrieveconversation)
- `get_contact(contact_id)`:
  [Get a contact](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/contacts/showcontact)
- `reply(conversation_id, body)`:
  [Reply to a conversation](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations/replyconversation)

`search_conversations` takes the `query` and the `sort` of the search in
`body`. The client sets `pagination`. It reads each page of the result, 150
conversations at a time, and returns the conversations in order.

`get_conversation` returns the conversation with its parts. `params` holds
Intercom's query parameters, such as `{"display_as": "plaintext"}`. Without
`page` in `params`, Intercom gives the 500 most recent parts. To read each part
of a longer conversation, pass `page` and `per_page`, and read the next page
until `conversation_parts.pages.next` is null.

`reply` adds one part to the conversation as an admin, with `"type": "admin"`
in `body`. `body` names the admin in `admin_id`, and the kind of the part in
`message_type`: `comment` is a reply that the contact gets, and `note` is an
internal note that only teammates see. The client sets neither of them.

The client sends `Intercom-Version: 2.18`. Without the header, Intercom answers
in the version that the app sets in the Developer Hub.

Intercom takes no idempotency key. A reply that runs again adds the part again,
and the contact gets the comment twice. A step that stops after Intercom added
the part runs again. So reply in a step of its own with no `retries`, and in
that step, read the conversation with `get_conversation` before you reply. Do
not reply when the part of the admin is already there.

When Intercom refuses a request, the client raises `IntercomError`, from
`druks.services.intercom`. Its message names the request, Intercom's status,
and the code and the message of each error. The client sends each request once,
so a 429 of the
[rate limits](https://developers.intercom.com/docs/references/rest-api/errors/rate-limiting)
raises `IntercomError` too. After a 401 `unauthorized`, paste the current
access token of the app on the card. After a 401 `token_unauthorized`, give the
access token the permission that the call needs.
