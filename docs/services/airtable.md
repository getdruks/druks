---
title: "Airtable"
description: "Connect a personal access token of Airtable, and see what it reaches."
---

Druks has one Airtable service: `airtable`. It acts with one personal access
token of an Airtable account. It is in an installation when an enabled app uses
it or `[services.airtable]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a personal access token

The person who makes the token must be a collaborator on each base that an app
uses.

1. In Airtable's [developer hub](https://airtable.com/create/tokens), click
   **Create token**, and name the token. Airtable shows the name in the
   revision history of each record that the token changes.
2. Add the scopes that your apps need:
   - `data.records:read` for `list_records`
   - `data.records:write` for `create_records` and `update_records`
   - `schema.bases:read` for `list_bases` and `list_tables`
3. Under **Access**, add each base that an app uses, and no other base.
4. Create the token, and copy it. Airtable shows it only once. Paste it as the
   API key on the Airtable card in **Settings → Connections → Services**.

Druks checks the token with
[`GET /v0/meta/whoami`](https://airtable.com/developers/web/api/get-user-id-scopes),
which needs no scope. The card takes only a personal access token, because
Airtable no longer accepts the API keys of accounts.

## What the token permits

The token acts as the person who made it. It reaches each base under
**Access**, with each scope of the token. In a base, it can do only what that
person can do. Druks cannot narrow it for an app, a step, or a request, because
Airtable gives no token with less. So `airtable` gives no names for `access`.
Give the token only the scopes and the bases that your apps need.

The person can change the scopes and the bases of the token later, on its page
in the developer hub. Druks does not see the change. A token does not expire,
unless an admin of an Enterprise organization limits the lifetime of tokens.
When Airtable refuses the token with HTTP 401, such as after the person
regenerates it, paste the current token on the card.

A step of an App file that lists `airtable.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to `api.airtable.com`, so the token never enters the box.

## Airtable in a Python app

`Airtable.get_client()`, from `druks.services.airtable`, gives the client of
the token. It makes these calls of the
[Airtable Web API](https://airtable.com/developers/web/api/introduction). Each
call sends Airtable's JSON as it is, and returns Airtable's answer:

- `list_bases()`:
  [List bases](https://airtable.com/developers/web/api/list-bases), the bases
  that the token reaches
- `list_tables(base_id)`:
  [Get base schema](https://airtable.com/developers/web/api/get-base-schema),
  each table of the base with its fields and views
- `list_records(base_id, table, body=None)`:
  [List records](https://airtable.com/developers/web/api/list-records)
- `create_records(base_id, table, body)`:
  [Create records](https://airtable.com/developers/web/api/create-records)
- `update_records(base_id, table, body)`:
  [Update multiple records](https://airtable.com/developers/web/api/update-multiple-records),
  with `PATCH`, so Airtable changes only the fields that `body` names

`table` is the ID or the name of a table. Prefer IDs: a person can rename a
table or a field in Airtable, and its ID stays. `list_tables` gives the ID of
each table and each field. With `"returnFieldsByFieldId": true` in `body`,
Airtable keys the fields of each record by ID.

`list_records` sends `body` to `POST /v0/{base_id}/{table}/listRecords`, which
takes the parameters of List records in the body, such as `filterByFormula`,
`fields`, and `sort`. So a formula needs no URL encoding, and a long formula
does not go over the limit of Airtable for a URL. `list_bases` and
`list_records` read each page of the list, and return its items in order.

Airtable takes at most 10 records in one create or update. The client sends
each request once, so a 429 of the
[rate limits](https://airtable.com/developers/web/api/rate-limits) raises
`AirtableError`. Airtable then refuses requests for 30 seconds.

Airtable takes no idempotency key. A create that runs again makes the records
again. A step that stops after Airtable made the records runs again. So to make
a record once, send it to `update_records` with `performUpsert`, which names
the fields that hold a unique value of the record. Airtable changes the record
that has the value, or makes it when no record has it. Do not set `retries` on
a step that calls `create_records`.

When Airtable refuses a request, the client raises `AirtableError`, from
`druks.services.airtable`. Its message names the request, and Airtable's
status, error type, and message. A token that does not reach the base gets
HTTP 403 `INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND`, as a base or a table that
does not exist does.
