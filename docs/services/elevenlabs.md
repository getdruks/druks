---
title: "ElevenLabs"
description: "Connect an ElevenLabs API key to make speech, and see what it reaches and what it spends."
---

Druks has one ElevenLabs service: `elevenlabs`. It acts with one API key of
your ElevenLabs workspace. It is in an installation when an enabled app uses it
or `[services.elevenlabs]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In ElevenLabs, open
   [API Keys](https://elevenlabs.io/app/developers/api-keys), and create a key.
   In a workspace with more than one seat, a workspace admin can create the
   key for a service account instead, in **Workspace settings → Service
   Accounts**. ElevenLabs recommends a service account for a backend, because
   its key keeps working when a person leaves the workspace. A new service
   account has access to no resources of the workspace: add it to a group, or
   share resources with it, such as the voices that your apps use. See
   [API Keys](https://elevenlabs.io/docs/overview/administration/workspaces/api-keys)
   and
   [Service Accounts](https://elevenlabs.io/docs/overview/administration/workspaces/service-accounts).
2. Keep **Restrict Key** on, and give the key only the access that your apps
   need:
   - Read access to **User**. Druks checks the key with it, so each key needs
     it.
   - **Text to Speech** for `create_speech` and `stream_speech`
   - Read access to **Voices** for `list_voices`
   - Read access to **Models** for `list_models`
3. Set a credit limit on the key. After the key spends its limit in a month,
   ElevenLabs refuses each request of the key that costs credits.
4. Copy the key. ElevenLabs shows the whole key only once. Paste it as the API
   key on the ElevenLabs card in **Settings → Connections → Services**.

Druks checks the key with
[`GET /v1/user`](https://elevenlabs.io/docs/api-reference/user/get), and the
card shows the email of the user of the key and the tier of the user's
subscription.

A user API key can have an expiry. After the expiry, ElevenLabs refuses the key
with HTTP 401. Then paste a new key on the card.

## What the API key permits

A user API key has its user's access to the resources of the workspace. A key
of a service account has the access of the service account. ElevenLabs narrows
a key by the endpoints that it permits, by a credit limit, and by IP address.
See [Authentication](https://elevenlabs.io/docs/api-reference/authentication).
Druks cannot narrow the key further for an app, a step, or a request. So
`elevenlabs` gives no names for `access`.

Each request of speech spends ElevenLabs credits, up to the credit limit of the
key. See [API pricing](https://elevenlabs.io/pricing/api). When the key
allows only some IP addresses, ElevenLabs refuses each request from another
address with HTTP 403. Add the address that Druks sends from.

A workspace in an isolated environment of ElevenLabs'
[data residency](https://elevenlabs.io/docs/overview/administration/data-residency)
is a separate workspace, with its own keys at another API host. Druks sends the
key only to `api.elevenlabs.io`, so it does not reach such a workspace.

A step of an App file that lists `elevenlabs.api_key` in `secrets` holds the
whole reach of the key. The secrets proxy puts in the key only on requests to
`api.elevenlabs.io`, so the key never enters the box. The step sends the key in
the `xi-api-key` header, as `-H "xi-api-key: $ELEVENLABS_API_KEY"`.

## ElevenLabs in a Python app

`Elevenlabs.get_client()`, from `druks.services.elevenlabs`, gives the client
of the key. It makes these calls of the
[ElevenLabs API](https://elevenlabs.io/docs/api-reference/introduction). Each
call sends ElevenLabs' JSON as it is, and returns ElevenLabs' answer:

- `list_voices(params=None)`:
  [List voices](https://elevenlabs.io/docs/api-reference/voices/search)
- `list_models()`:
  [List models](https://elevenlabs.io/docs/api-reference/models/list)
- `create_speech(voice_id, text, options=None, *, model_id, output_format)`:
  [Create speech](https://elevenlabs.io/docs/api-reference/text-to-speech/convert)
- `stream_speech(voice_id, text, options=None, *, model_id, output_format)`:
  [Stream speech](https://elevenlabs.io/docs/api-reference/text-to-speech/stream)

`list_voices` reads each page of the voices that `params`, ElevenLabs' query
parameters, find, such as `{"voice_type": "personal"}`. It reads 100 voices at
a time, and returns the voices in order. Each voice holds the `voice_id` that
both speech calls take.

Each speech call names its voice, its model, and its output format, such as
`"mp3_44100_128"`. ElevenLabs has a default model and a default format, but the
client always sends the ones of the call. So a change of a default at
ElevenLabs changes no app. `options` holds the other fields of ElevenLabs'
body, such as `voice_settings` or `language_code`.

`create_speech` returns the bytes of the audio in `audio`, and the ID that
ElevenLabs gave the request in `request_id`. `request_id` is empty when
ElevenLabs gives none.

For a stream, use `async with client.stream_speech(...) as (request_id, chunks)`.
Read the audio with `async for chunk in chunks` inside the block. The client
closes the stream on exit, including cancellation. It does not retry an
interrupted request.

ElevenLabs documents no idempotency key for speech. A workflow that resumes
after the step that made the speech gets what that step returned, and makes no
other speech. A step that stops after ElevenLabs makes the speech, but before
the step ends, runs again. It makes the audio again, and ElevenLabs charges for
it again. So do not set `retries` on that step.

Druks keeps what a step returns, to reuse it on a replay. See
[Durability and recovery](/concepts#durability-and-recovery). Druks
[files](/files) do not take bytes that an app makes. So the step that makes the
audio also sends it or stores it, and returns only small facts, such as the
`request_id`.

When ElevenLabs refuses a request, the client raises `ElevenlabsError`, from
`druks.services.elevenlabs`. Its message names the request, and ElevenLabs'
status, error code, and message. For a list of validation errors, it gives
the fields and error types and omits the submitted values.
Its `status_code`, `code`, and `request_id`
hold the status, the error code, such as `voice_not_found` or
`insufficient_credits`, and the ID of the request. ElevenLabs support asks for
that ID. `code` and `request_id` are empty when ElevenLabs gives none. See
[Errors](https://elevenlabs.io/docs/eleven-api/resources/errors). The client
sends each request once, so a 429 of the rate limits, or of the concurrency
limit of the plan, raises `ElevenlabsError` too. See
[API - Error Code 429](https://elevenlabs.io/docs/help-center/technical/api-error-code-429).
