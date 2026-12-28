---
title: "Deepgram"
---

## Connect an API key

1. In the [Deepgram Console](https://console.deepgram.com), select the project
   in the **Projects** menu at the top left. Open **Settings**, then
   **API Keys**, and click **Create a New API Key**. See
   [Creating API keys](https://developers.deepgram.com/docs/create-additional-api-keys).
2. Set **Permissions** to **Member**, and choose the **Expiration** of the key.
3. Click **Create Key**, and copy the key. Deepgram shows it once.
4. Paste the key as the API key on the Deepgram card in **Settings → Connections**.

Druks checks the key with
[`GET /v1/projects`](https://developers.deepgram.com/reference/manage/projects/list),
and shows the project name. Replace the key before it expires.

## Access

A key acts in its project with each permission of its role. Member is the
narrowest role. It holds `usage:write`, which a transcription needs, and
`project:read`. It also holds `project:write`, `usage:read`, and `keys:read`
and `keys:write` for the keys that it created. See
[Working with roles & API scopes](https://developers.deepgram.com/guides/deep-dives/working-with-roles).
Transcriptions consume project credits. HTTP 402 can indicate insufficient credit.
HTTP 429 can indicate that the project exceeded its [concurrent request limit](https://developers.deepgram.com/reference/api-rate-limits).

[Deepgram client](/clients/deepgram)
