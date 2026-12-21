---
title: "Typeform"
description: "Connect a Typeform personal access token, read the responses of forms, and receive each new response."
---

Druks has one Typeform service: `typeform`. It acts with a personal access
token of one Typeform user. It is in an installation when an enabled app uses
it or `[services.typeform]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a personal access token

1. Sign in to Typeform as the user whose forms your apps use. In the menu next
   to your name, click **Account**, then **Personal tokens**, then
   **Generate a new token**. See
   [Personal access token](https://www.typeform.com/developers/get-started/personal-access-token/).
2. Name the token, and select the
   [scopes](https://www.typeform.com/developers/get-started/scopes/) that your
   apps need:
   - `accounts:read`, which Druks checks the token with
   - `forms:read` for `get_form`
   - `responses:read` for `list_responses`
   - `webhooks:write` for `create_webhook` and `delete_webhook`
3. Make up a webhook signing secret, such as the output of
   `openssl rand -hex 32`.
4. On the Typeform card in **Settings → Connections → Services**, paste the
   token as the API key, and the secret as the webhook signing secret. Leave
   the API host empty, unless your account keeps its responses in Typeform's EU
   Responses Data Center. See [The API host](#the-api-host).

Druks checks the token with `GET /me` at the API host of the card, and the card
shows the alias and the email of the account. See
[Get hands-on with practice requests](https://www.typeform.com/developers/get-started/hands-on/).

## The API host

The card takes one of the hosts of Typeform's API, and each call of Druks goes
to that host:

- `api.typeform.com`, which the card takes when you leave the API host empty
- `api.eu.typeform.com` or `api.typeform.eu`, for an Enterprise account with
  Typeform's EU Responses Data Center. Ask your Customer Success Manager at
  Typeform which one.

Typeform keeps the responses of an account in one region. At the host of
another region, `list_responses` finds no response, and a webhook that
`create_webhook` adds there does not work. `get_form` finds the form at
`api.typeform.com` and at `api.eu.typeform.com`, and the `responses` link in
its `_links` names the host of the responses of the form. The new EU region, at
`api.typeform.eu`, has tokens of its own. See
[Interacting with the EU Responses Data Center](https://www.typeform.com/developers/get-started/responses-data-center/).

## What the token permits

The token acts as the user who made it, with each of its scopes. Druks cannot
narrow the token for an app, a step, or a request, so `typeform` gives no names
for `access`. Give the token only the scopes that your apps need.

A step of an App file that lists `typeform.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to the API host of the card, so the token never enters the box. The box also
holds the API host in `TYPEFORM_API_HOST`. The step sends the token as
`-H "Authorization: Bearer $TYPEFORM_API_KEY"`.

## Receive responses

Typeform sends each new response of a form to
`https://<webhook-host>/_external/typeform/events/` when the form has a webhook
to that URL with the signing secret of the card. An app adds such a webhook
with `create_webhook`. The URL starts with `urls.webhook_host`, or else
`urls.endpoint`, so set one of them before an app adds a webhook. See
[Webhooks](https://www.typeform.com/developers/webhooks/).

Druks checks the `Typeform-Signature` header of each delivery: `sha256=` and the
HMAC-SHA256 of the body with the signing secret, in base64. It refuses a
delivery with another signature with HTTP 401. See
[Secure your webhooks](https://www.typeform.com/developers/webhooks/secure-your-webhooks/).
Typeform sends a delivery that failed again later. It disables the webhook at
once when Druks answers HTTP 404 or 410, such as when the service is not in the
installation.

A webhook keeps the secret that it was created with. When you change the secret
on the card, run `create_webhook` again with the same tag.

Druks publishes each response one time, a delivery that Typeform sends again
included. Each response publishes `typeform.form_response`, with these fields:

- `form_id`
- `response_id`: the `token` of the response, which the Responses API calls
  `response_id`. The `before` and `after` of `list_responses` take it.
- `submitted_at`
- `answers`: the answers as Typeform sends them in its
  [webhook payload](https://www.typeform.com/developers/webhooks/example-payload/).
  Each answer has its `type`, its value under the name of its type, such as
  `text`, `choice`, or `file_url`, and the `id`, the `type`, and the `ref` of
  its `field`. Match an answer to its question by the `id` of the field. The
  text of a question is not in an answer, so a change of the text changes no
  answer. A question that the respondent did not answer has no answer. A file
  upload gives the URL of the file, and Druks downloads no file.
- `hidden`: the value of each hidden field of the form, by its name, or `{}`
  for a form with no hidden field

A Python app subscribes to the event, and an App file starts a workflow on it,
such as with
`typeform.form_response: {when: "{{ event.form_id == '<form-id>' }}"}` in
`onEvent`. See
[A start by an event](/manifest-files#a-start-by-an-event).

## Typeform in a Python app

`Typeform.get_client()`, from `druks.services.typeform`, gives the client of
the token at the API host of the card. It makes these calls of the
[Typeform API](https://www.typeform.com/developers/get-started/).

- `get_form(form_id)`:
  [Retrieve form](https://www.typeform.com/developers/create/reference/retrieve-form/),
  with its `fields`, its `hidden` fields, and its `_links`
- `list_responses(form_id, params=None)`:
  [Retrieve responses](https://www.typeform.com/developers/responses/reference/retrieve-responses/),
  which returns one page of responses
- `create_webhook(form_id, tag)`:
  [Create or update webhook](https://www.typeform.com/developers/webhooks/reference/create-or-update-webhook/),
  for each new response of the form, to the URL of Druks, with the signing
  secret of the card. The client removes the signing secret from the result.
  `tag` names the webhook on the form, such as `druks`.
- `delete_webhook(form_id, tag)`:
  [Delete webhook](https://www.typeform.com/developers/webhooks/reference/delete-webhook/)

`params` of `list_responses` holds Typeform's query parameters. They bound the
responses by time, such as `{"since": "2026-12-01T00:00:00Z"}` and `until`, or
by the token of a response, such as `{"after": response_id}` for the responses
after the last one that an app read. Set `page_size` to request up to 1,000
responses. Typeform returns the newest completed responses first by default.
To read the next page in that order, pass the last token of a full page as
`{"before": page[-1]["token"]}`. Keep the same filters and page size.
The Responses API can leave out the responses of the last 30 minutes or so. See
[Responses API](https://www.typeform.com/developers/responses/).

Typeform takes no idempotency key. `create_webhook` puts the webhook of its tag
on the form, so a create that runs again with the same tag changes that
webhook, and adds no second one. Give each installation of Druks its own tag:
another installation that puts a webhook with the same tag on the form takes
the webhook. A `delete_webhook` that runs again raises `TypeformError` with
HTTP 404.

When Typeform refuses a request, the client raises `TypeformError`, from
`druks.services.typeform`. Its message names the request, and Typeform's
status, and the `code` and the `description` of its error, such as HTTP 404 for
a form that someone deleted. See
[Troubleshooting](https://www.typeform.com/developers/troubleshooting/). The
client sends each request once, so a 429 of the rate limit of the
[Create and Responses APIs](https://www.typeform.com/developers/get-started/),
two requests a second for each account, raises `TypeformError` too.
