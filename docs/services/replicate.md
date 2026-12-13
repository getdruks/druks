---
title: "Replicate"
description: "Connect a Replicate API token, and see what it reaches and what it spends."
---

Druks has one Replicate service: `replicate`. It acts with one API token of
your Replicate account. It is in an installation when an enabled app uses it or
`[services.replicate]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API token

1. Sign in to Replicate with the account that pays for your predictions, and
   open the [API tokens](https://replicate.com/account/api-tokens) page.
2. Create a token, and give it a name such as `Druks`.
3. Paste the token as the API key on the Replicate card in **Settings →
   Connections → Services**.

Druks checks the token with
[`GET /v1/account`](https://replicate.com/docs/reference/http#account.get),
and the card shows the username of the account, and whether the account is a
user or an organization.

When you disable a token, Replicate refuses each request with it. Then create
a new token, and paste it on the card.

## What the API token permits

The token acts as the user or the organization of its account. Replicate
documents no permissions that narrow a token. So Druks cannot narrow the token
for an app, a step, or a request, and `replicate` gives no names for `access`.
See [API tokens](https://replicate.com/docs/topics/security/api-tokens).

Replicate bills the predictions of the token to the account. A prediction that
fails costs nothing. A prediction of an official model that you cancel can
still cost. See [Billing](https://replicate.com/docs/topics/billing).

A step of an App file that lists `replicate.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to `api.replicate.com`, so the token never enters the box.

## Replicate in a Python app

`Replicate.get_client()`, from `druks.services.replicate`, gives the client of
the token. It makes these calls of the
[Replicate HTTP API](https://replicate.com/docs/reference/http). Each call
sends Replicate's JSON as it is, and returns Replicate's answer, a prediction:

- `create_prediction(version, model_input)`:
  [Create a prediction](https://replicate.com/docs/reference/http#predictions.create).
  It returns the prediction at once, and does not wait for the model.
  `version` names the model: `owner/name` for an official model, such as
  `black-forest-labs/flux-schnell`, and `owner/name:version_id` or the
  64-character version id for each other model. `model_input` is the input of
  the model, such as `{"prompt": "A lighthouse at dawn"}`.
- `get_prediction(prediction_id)`:
  [Get a prediction](https://replicate.com/docs/reference/http#predictions.get)
- `cancel_prediction(prediction_id)`:
  [Cancel a prediction](https://replicate.com/docs/reference/http#predictions.cancel).
  Replicate cancels a prediction that is running.

A prediction goes on after `create_prediction` returns. To wait for it, read
it with `get_prediction` in a step, and
[sleep](/writing-an-app#wait-on-an-event) between two reads, until its status
is `succeeded`, `failed`, `canceled`, or `aborted`. A prediction that failed
holds the error of the model in `error`.

Replicate documents no idempotency key for a prediction. A workflow that
resumes after the step that created the prediction gets the prediction of that
step, with its id, and creates no other prediction. A step that stops after
Replicate creates the prediction, but before the step ends, runs again and
creates a second prediction. So create the prediction in a step of its own,
and do not set `retries` on it.

The `output` of a prediction that succeeded is the output of the model, in the
shape that the model gives. A file in it is an HTTPS URL on
`replicate.delivery` or one of its subdomains, and the URL expires after an
hour. By default, Replicate also removes the input, the output, and the logs
of a prediction created through the API after an hour, and `output` is then
`null`. So copy each file and value that you keep within the hour. See
[Output files](https://replicate.com/docs/topics/predictions/output-files). The
client reads no file of the output, and sends the token only to
`api.replicate.com`.

When Replicate refuses a request, the client raises `ReplicateError`, from
`druks.services.replicate`. Its message names the request, Replicate's status,
and the `detail` of Replicate's error. The client sends each request once, so
a 429 of the [rate limits](https://replicate.com/docs/reference/http#rate-limits)
raises `ReplicateError` too.
