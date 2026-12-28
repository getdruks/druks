---
title: "Exa"
---

## Connect an API key

1. In the Exa dashboard, on the
   [API Keys](https://dashboard.exa.ai/api-keys) page, create a key for Druks.
2. Paste the key as the API key on the Exa card in **Settings → Connections**.

Druks checks the key with
[`GET /websets/v0/teams/me`](https://exa.ai/docs/websets/api/teams/get-team-info),
and the card shows the name of the team.

## Access

The key can call every Exa endpoint. Requests use team credits.
Set a lower rate limit for the key on the API Keys page if necessary.
For HTTP 402, check team credits and both the team and key [budgets](https://exa.ai/docs/admin/billing).

[Exa client](/clients/exa)
