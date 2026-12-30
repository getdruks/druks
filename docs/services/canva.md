---
title: "Canva"
description: "Let people sign in to Canva, and create, read, and export designs."
---

Druks has one Canva service: `canva`. Each person signs in to their own Canva
account through an app that you make in Canva's Developer Portal, and Druks
acts as that person. It is in an installation when an
enabled app uses it or `[services.canva]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Make a Canva app

A Canva app is public or private, and its type cannot change after you make it.
A private app is only for a team on Canva's Enterprise plan. An owner or an
administrator of the team approves it, and Canva does not review it. Canva
reviews a public app before its release. See
[Releasing apps](https://www.canva.dev/docs/apps/releasing-apps/),
[Managing private apps](https://www.canva.dev/docs/apps/managing-team-apps/),
and [Submitting apps](https://www.canva.dev/docs/apps/submitting-apps/).

1. In Canva's Developer Portal, open **Your apps**, and create a public or a
   private app.
2. Under **Outside Canva**, add `https://<dashboard-host>/api/oauth/callback`
   to **Redirect URLs**.
3. Select the scopes `profile:read`, `design:meta:read`, `design:content:read`,
   and `design:content:write`. Canva refuses a sign-in that asks for a scope that
   the app does not have.
4. Copy the client ID from **Credentials** under **Outside Canva →
   Configuration**, and generate a client secret.
5. On the Canva card in **Settings → Connections**, paste the client
   ID and the client secret.
6. Each person signs in to Canva in **Settings → Connections**.

A sign-in uses the authorization code flow with PKCE, which Canva requires for
a public or a private app. Druks sends the client ID and the client secret to
the token endpoint of Canva with HTTP Basic, as Canva recommends. See
[Authentication](https://www.canva.dev/docs/apps/rest-apis/authentication/).
Druks then reads the user with
[`GET /v1/users/me`](https://www.canva.dev/docs/apps/rest-apis/reference/users/users-me/),
and the name of the user with
[`GET /v1/users/me/profile`](https://www.canva.dev/docs/apps/rest-apis/reference/users/users-profile/),
which needs `profile:read`. Each sign-in asks for `profile:read`. The ID of the
user names the sign-in, and Settings shows the name.

Canva gives an access token for a short time, and a refresh token that works
one time. Druks refreshes the access token when a call needs it, and each
refresh gives a new refresh token. When Canva refuses a refresh with HTTP 400
`invalid_grant`, Druks revokes the sign-in, and the person signs in again in
Settings. See
[Generate an access token](https://www.canva.dev/docs/apps/rest-apis/reference/authentication/generate-access-token/).

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Canva | What it permits |
| --- | --- | --- | --- | --- |
| `canva` | `api.canva.com` | `canva.read` | `design:meta:read`, `design:content:read` | List and read designs, and export them |
| `canva` | `api.canva.com` | `canva.write` | `design:meta:read`, `design:content:read`, `design:content:write` | Also create designs |

A sign-in acts as its Canva user. It reaches the designs of that user, and the
designs that other people share with the user. Only that user can open the
editor or the view of a design from the addresses that Druks gets. A Python app
asks for the scopes of its calls with `Canva.with_scopes(...)`, and the consent
asks for the scopes of each app of the installation. See
[Connect provider accounts (OAuth)](/writing-an-app#connect-provider-accounts-oauth).

A step whose `access` names `canva.read` or `canva.write` gives its box the
sign-in of its record, as
[The sign-in in a box](/manifest-files#the-sign-in-in-a-box) says. The box
holds a placeholder in `CANVA`, and the secrets proxy puts in a fresh access
token only on requests to `api.canva.com`.

## Canva in a Python app

`Canva.get_client(connection)`, from `druks.services.canva`, gives the client
of the sign-in `connection`, such as one of
`await Canva.list_for_account(account)`. It makes these calls of the
[REST APIs](https://www.canva.dev/docs/apps/rest-apis/reference/) of Canva.
Each call sends Canva's JSON as it is, and returns the design or the export job
of Canva's answer:

- `list_designs(**params)`:
  [List designs](https://www.canva.dev/docs/apps/rest-apis/reference/designs/list-designs/)
- `get_design(design_id)`:
  [Get design](https://www.canva.dev/docs/apps/rest-apis/reference/designs/get-design/)
- `create_design(body)`:
  [Create design](https://www.canva.dev/docs/apps/rest-apis/reference/designs/create-design/)
- `create_export_job(design_id, format)`:
  [Create design export job](https://www.canva.dev/docs/apps/rest-apis/reference/exports/create-design-export-job/)
- `get_export_job(export_id)`:
  [Get design export job](https://www.canva.dev/docs/apps/rest-apis/reference/exports/get-design-export-job/)

`list_designs` takes the query parameters of Canva, such as `query="report"` or
`ownership="owned"`, and returns each design that Canva lists. For the next
page, the client sends the `continuation` of the last page to `api.canva.com`.

`create_design` takes the body of Canva, such as
`{"design_type": {"type": "preset", "name": "presentation"}, "title": "Q4 review"}`.
A design holds the address of its editor and of its view in `urls`. The
addresses expire.

`create_export_job` starts an export of the design in `format`, the export
format of Canva with the pages to export, such as
`{"type": "pdf", "pages": [1, 2]}`. It returns the job, which is
`in_progress`. Call `get_export_job` with the `id` of the job, and wait between
the calls, until the `status` of the job is `success`. Its `urls` then hold the
download URLs, in the order of the pages. When Canva could not finish the
export, `get_export_job` raises `CanvaError` with the code and the message of
Canva, such as `license_required`. The download URLs expire. Then
`get_export_job` raises `CanvaError` with HTTP 404 `not_found`, and a new
export gives new URLs. The page of the call says which formats need a paid
plan of Canva.

Canva documents no idempotency key. A `create_design` that runs again creates
another design, and a `create_export_job` that runs again starts another
export.

When Canva refuses a request, the client raises `CanvaError`, from
`druks.services.canva`. Its message names the request, the HTTP status, and
Canva's error: its code and its message. Canva answers `missing_scope` when
the access token does not have a scope that the call needs. See
[Error responses](https://www.canva.dev/docs/apps/rest-apis/error-responses/).
The client sends a request again only after an HTTP 401, with a new token.
So a 429 `too_many_requests` of the rate limit that the page of each call gives
raises `CanvaError` too.
