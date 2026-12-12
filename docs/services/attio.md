---
title: "Attio"
description: "Connect an access token of your Attio workspace, and see what it reaches."
---

Druks has one Attio service: `attio`. It acts with one access token of your
Attio workspace. It is in an installation when an enabled app uses it or
`[services.attio]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an access token

A workspace admin creates the access token in Attio. Attio's help calls it an
[API key](https://attio.com/help/apps/other-apps/generating-an-api-key).

1. In Attio, open the menu beside the name of the workspace, and click
   **Workspace settings**. On the **Developers** tab, click
   **+ New access token**, and give the token a name.
2. Under **Scopes**, give the token the scopes that your apps need:
   - `record_permission:read` and `object_configuration:read` for
     `query_records`
   - `record_permission:read-write` and `object_configuration:read` for
     `assert_record`
   - `list_entry:read-write` and `list_configuration:read` for `assert_entry`
   - `note:read-write`, `record_permission:read`, and
     `object_configuration:read` for `create_note`

   Give the token `record_permission:read-write` in place of
   `record_permission:read` only when an app makes or changes records.
3. Copy the access token. Paste it as the API key on the Attio card in
   **Settings → Connections → Services**.

Druks checks the token with
[`GET /v2/self`](https://docs.attio.com/rest-api/endpoint-reference/meta/identify),
and the card shows the name of the workspace. The token does not expire. When
an admin deletes it, paste a new access token on the card.

## What the access token permits

The token acts as the whole workspace, not as one member, with each scope that
it holds. Druks cannot narrow it for an app, a step, or a request, because
Attio gives no token with less. So `attio` gives no names for `access`. Give
the token only the scopes that your apps need. An admin can change the scopes
of the token in Attio, and the card keeps the same token.

A step of an App file that lists `attio.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.attio.com`, so the token never enters the box.

## Attio in a Python app

`Attio.get_client()`, from `druks.services.attio`, gives the client of the
token. It makes these calls of the
[Attio REST API](https://docs.attio.com/rest-api/overview). Each call sends
Attio's JSON as it is, and returns Attio's answer. A call names an object or a
list by its id or its slug, such as `companies`, and an attribute by its id or
its slug, such as `domains`.

- `query_records(object_id, body=None)`:
  [List records](https://docs.attio.com/rest-api/endpoint-reference/records/list-records),
  where `body` holds the `filter` and the `sorts`
- `assert_record(object_id, matching_attribute, body, *, multiselect_values="replace")`:
  [Upsert a record](https://docs.attio.com/rest-api/endpoint-reference/records/upsert-a-record)
- `assert_entry(list_id, body, *, multiselect_values="replace")`:
  [Upsert a list entry by parent](https://docs.attio.com/rest-api/endpoint-reference/entries/upsert-a-list-entry-by-parent)
- `create_note(body)`:
  [Create a note](https://docs.attio.com/rest-api/endpoint-reference/notes/create-a-note)

`query_records` reads each page of the records, 500 at a time, and returns them
in order.

`multiselect_values` is how Attio writes each multiselect attribute of a record
or an entry that exists. With `"replace"`, the default of Attio, an assert
removes each value of the attribute that `body` does not hold, such as a
category of a company. Pass `"add"` to keep those values.

An assert finds the record or the entry before it writes, so a step that
asserts can run again. Attio takes no idempotency key, and a `create_note` that
runs again makes a second note. So create a note in a step of its own with no
`retries`. When the step gets no answer, the note can be on the record.

When Attio refuses a request, the client raises `AttioError`, from
`druks.services.attio`. Its message names the request, and Attio's status,
error code, and message. Attio refuses a call with HTTP 403 when the token
lacks a scope that the call needs. The client sends each request once, so a 429
of the [rate limits](https://docs.attio.com/rest-api/guides/rate-limiting)
raises `AttioError` too.
