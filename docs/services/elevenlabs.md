---
title: "ElevenLabs"
---

## Connect an API key

1. Create a key in [API Keys](https://elevenlabs.io/app/developers/api-keys). In a multi-seat workspace, an admin can use **Workspace settings → Service Accounts**. A [service account](https://elevenlabs.io/docs/overview/administration/workspaces/service-accounts) keeps access when a person leaves. Give it access to the voices your apps need.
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
   key on the ElevenLabs card in **Settings → Connections**.

Druks checks the key with
[`GET /v1/user`](https://elevenlabs.io/docs/api-reference/user/get), and shows the account email and subscription tier.

Replace expired user keys to resolve HTTP 401 errors.

## Access

The key inherits the user’s or service account’s access. Speech requests consume [credits](https://elevenlabs.io/pricing/api).
If you [restrict IP addresses](https://elevenlabs.io/docs/api-reference/authentication), allow the Druks server’s outbound address to prevent HTTP 403 errors.

A workspace in an isolated environment of ElevenLabs'
[data residency](https://elevenlabs.io/docs/overview/administration/data-residency)
is a separate workspace, with its own keys at another API host. Druks sends the
key only to `api.elevenlabs.io`, so it does not reach such a workspace.

[ElevenLabs client](/clients/elevenlabs)
