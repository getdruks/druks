---
title: "fal"
description: "Connect a fal API key, and see what it reaches and what it spends."
---

Druks has one fal service: `fal`. It acts with one API key of your fal
account. It is in an installation when an enabled app uses it or
`[services.fal]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. Sign in to fal. In the top-right corner of the dashboard, pick the account
   that pays for your requests: your own account or a team. A key belongs to
   the account that creates it, and each member of a team shares the keys of
   the team. See
   [Get Your API Key](https://fal.ai/docs/documentation/setting-up/authentication).
2. On the [Keys](https://fal.ai/dashboard/keys) page, click **Create Key**, and
   give the key a name such as `Druks`.
3. Choose the `API` preset. Or give the key a custom policy with only the
   permissions that `fal` uses: `models:requests:submit`,
   `models:requests:read`, and `models:requests:cancel`.
4. Copy the key. fal shows it once.
5. Paste the key as the API key on the fal card in **Settings → Connections →
   Services**.

Druks checks the key with
[`GET /v1/models/pricing`](https://fal.ai/docs/platform-apis/v1/models/pricing)
of fal's Platform API, for the price of `fal-ai/flux/dev`. The call needs no
permission of the key, and it runs no model. fal names no account in its
answer, so the card keeps no fact.

When a key expires or you revoke it, fal refuses each request with it. Then
create a new key, and paste it on the card.

## What the API key permits

The key acts as its account, with the permissions of the key. The `API` preset
also permits the key to share requests, read the model catalog and model
analytics, run workflows, upload and download files, and create short-lived
auth tokens. When you create a key, fal can also limit it to a list of models.
You cannot change that list later. Druks cannot narrow the key for an app, a
step, or a request, so `fal` gives no names for `access`. See
[Key-Based Authentication](https://fal.ai/docs/documentation/model-apis/authentication/key-based).

fal bills the requests of the key to the account. See
[Model API Pricing](https://fal.ai/docs/documentation/model-apis/pricing).
When the credit balance of the account drops below its lock threshold, fal
locks the account, and refuses each request with HTTP 403. To watch or limit
what a key spends, see
[Spending Controls](https://fal.ai/docs/documentation/organizations/spending-controls).

A step of an App file that lists `fal.api_key` in `secrets` holds the whole
reach of the key at `queue.fal.run`. The secrets proxy puts in the key only on
requests to `queue.fal.run`, so the key never enters the box. The step sends
`Authorization: $FAL_API_KEY`, and the proxy puts `Key` before the key. So the
step can submit, read, and cancel requests. It cannot use the key with the
synchronous API at `fal.run` or the Platform API at `api.fal.ai`. A file of an
output is public by default, so the step reads it at its URL with no key.

## fal in a Python app

`Fal.get_client()`, from `druks.services.fal`, gives the client of the key. It
makes these calls of the queue of fal's
[Inference API](https://fal.ai/docs/api-reference/inference-api). Each call
sends fal's JSON as it is, and returns fal's answer:

- `submit_request(model_id, model_input)`:
  [Submit a request](https://fal.ai/docs/api-reference/inference-api/queue/submit).
  It returns the request at once, with its `request_id`, and does not wait for
  the model. `model_id` is the ID of the model, with its endpoint path when it
  has one, such as `fal-ai/flux/dev`. `model_input` is the input of the model,
  such as `{"prompt": "A lighthouse at dawn"}`.
- `get_request_status(model_id, request_id, *, logs=False)`:
  [Get request status](https://fal.ai/docs/api-reference/inference-api/queue/status),
  `IN_QUEUE`, `IN_PROGRESS`, or `COMPLETED`. With `logs=True`, the status
  holds the logs of the runner, which fal gives only to the owner of the model.
- `get_request_result(model_id, request_id)`:
  [Get request result](https://fal.ai/docs/api-reference/inference-api/queue/result),
  the output of the model
- `cancel_request(model_id, request_id)`:
  [Cancel a request](https://fal.ai/docs/api-reference/inference-api/queue/cancel)

Give each call the `model_id` that you submitted the request to. fal keeps a
request under the owner and the app of its model, such as `fal-ai/flux` for
`fal-ai/flux/dev`, so the client leaves the endpoint path out of the status,
the result, and the cancel.

Each model has its own input and output. See the page of the model in the
[fal model gallery](https://fal.ai/models).

A request goes on after `submit_request` returns. To wait for it, read its
status with `get_request_status` in a step, and
[sleep](/writing-an-app#wait-on-an-event) between reads. Set a limit on the
number of reads. If you reach the limit, keep the request ID to check again
later. When the status is `COMPLETED`, call `get_request_result`. A request that
failed or that a cancel stopped is `COMPLETED` too, and `get_request_result`
raises `FalError` for it.

fal documents no idempotency key for a request. A workflow that resumes after
the step that submitted the request gets the request of that step, with its
`request_id`, and submits no other request. A step that stops after fal queues
the request, but before the step ends, runs again and submits a second
request. So submit the request in a step of its own, and do not set `retries`
on it.

fal keeps a result and the files of an output for a limited time, and anyone
with the URL of a file can read it. So copy each file that you keep. See
[Data Retention & Storage](https://fal.ai/docs/documentation/model-apis/media-expiration).
The client reads no file of the output, so the key never goes to the host of
a file.

When fal refuses a call, the client raises `FalError`, from
`druks.services.fal`. The message gives the call and HTTP status. It includes
the error type, field location and request ID when available. It omits the
model input. The client sends each call once.
