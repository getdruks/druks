---
title: "Deepgram"
description: "Connect a Deepgram API key, and see what it permits and what it spends."
---

Druks has one Deepgram service: `deepgram`. It acts with one API key of a
Deepgram project. It is in an installation when an enabled app uses it or
`[services.deepgram]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. In the [Deepgram Console](https://console.deepgram.com), select the project
   in the **Projects** menu at the top left. Open **Settings**, then
   **API Keys**, and click **Create a New API Key**. See
   [Creating API keys](https://developers.deepgram.com/docs/create-additional-api-keys).
2. Set **Permissions** to **Member**, and choose the **Expiration** of the key.
   See [What the API key permits](#what-the-api-key-permits).
3. Click **Create Key**, and copy the key. Deepgram shows it once.
4. Paste the key as the API key on the Deepgram card in **Settings →
   Connections → Services**.

Druks checks the key with
[`GET /v1/projects`](https://developers.deepgram.com/reference/manage/projects/list),
and the card shows the name of the project of the key. When the key expires,
paste a new key on the card.

## What the API key permits

A key acts in its project with each permission of its role. Member is the
narrowest role. It holds `usage:write`, which a transcription needs, and
`project:read`. It also holds `project:write`, `usage:read`, and `keys:read`
and `keys:write` for the keys that it created. See
[Working with roles & API scopes](https://developers.deepgram.com/guides/deep-dives/working-with-roles).
Druks cannot narrow the key for an app, a step, or a request, so `deepgram`
gives no names for `access`.

Each transcription spends the credits of the project. When the project has no
credits for a transcription, Deepgram refuses it with HTTP 402. Deepgram limits
the concurrent requests of the project, not of the key, and refuses a request
over the limit with HTTP 429. See
[API rate limits](https://developers.deepgram.com/reference/api-rate-limits).

A step of an App file that lists `deepgram.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.deepgram.com`, so the key never enters the box. The step sends the key
after the word `Token`, as `-H "Authorization: Token $DEEPGRAM_API_KEY"`.

## Deepgram in a Python app

`Deepgram.get_client()`, from `druks.services.deepgram`, gives the client of the
key. Its calls transcribe a recording with
[`POST /v1/listen`](https://developers.deepgram.com/reference/speech-to-text/listen-pre-recorded),
and return Deepgram's answer as it is:

- `transcribe_url(url, params=None)`: the recording that Deepgram fetches from
  `url`
- `transcribe_file(content, params=None)`: the bytes of a recording, or an async
  iterable of its bytes, which the client streams

`params` holds Deepgram's query parameters, such as `model`, `language`,
`punctuate`, and `diarize_model`.

Deepgram keeps no transcript, so transcribe in a step. When the run resumes,
Druks reads the answer from the checkpoint of the step. Deepgram takes no
idempotency key. A step that runs again after an interruption sends the
recording again, and Deepgram charges for it again.

When a transcription takes more than 10 minutes, or 20 minutes with Whisper,
Deepgram answers HTTP 504. The client waits that long for the answer. See
[Limits](https://developers.deepgram.com/docs/pre-recorded-audio#limits).

When Deepgram refuses a request, the client raises `DeepgramError`, from
`druks.services.deepgram`. Its message names the request, and Deepgram's
status, error code, message, and request ID, such as `ASR_PAYMENT_REQUIRED`
with HTTP 402. Give the request ID to Deepgram's support when you ask about a
request. The client sends each request once, so a 429 raises `DeepgramError`
too. See [Errors](https://developers.deepgram.com/reference/errors).
