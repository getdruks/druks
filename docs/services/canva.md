---
title: "Canva"
---

## Make a Canva app

Choose the app type before you create it. You cannot change it later. Canva [reviews public apps](https://www.canva.dev/docs/apps/submitting-apps/). A team owner or administrator approves [private apps](https://www.canva.dev/docs/apps/managing-team-apps/) on Canva Enterprise.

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

Druks uses [OAuth with PKCE](https://www.canva.dev/docs/apps/rest-apis/authentication/) and requests `profile:read` to show the account name.
Druks renews [tokens](https://www.canva.dev/docs/apps/rest-apis/reference/authentication/generate-access-token/) automatically.
If Canva returns `invalid_grant` on refresh, sign in again.

## Access

| Service | Host | Name in `access` | Scope of Canva | What it permits |
| --- | --- | --- | --- | --- |
| `canva` | `api.canva.com` | `canva.read` | `design:meta:read`, `design:content:read` | List and read designs, and export them |
| `canva` | `api.canva.com` | `canva.write` | `design:meta:read`, `design:content:read`, `design:content:write` | Also create designs |

Users can work with their own designs and designs others share with them.
Only the connected Canva user can open the returned editor and viewer links.
Python apps declare scopes with [`Canva.with_scopes(...)`](/build/python/oauth). Consent covers the combined requests of installed apps.

A [YAML step](/build/yaml/access) uses the sign-in on its record. The sandbox gets a placeholder in `CANVA`. The proxy supplies the token only for `api.canva.com`.

[Canva client](/clients/canva)
