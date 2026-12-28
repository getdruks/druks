---
title: "Vercel"
---

## Connect an access token

1. Find the ID of the team of your projects. In Vercel, open the team, then
   **Settings** → **General**, and copy the **Team ID**, such as
   `team_1a2b3c4d5e6f7g8h9i0j1k2l`. See
   [Find your team ID](https://vercel.com/docs/accounts#find-your-team-id).
2. Open [Account Tokens](https://vercel.com/account/tokens) in the settings of
   your account, and name the token, such as `Druks`.
3. Open **Scope**, select the team, then **All Projects**. See
   [Access tokens](https://vercel.com/docs/accounts/access-tokens).
4. Choose an expiration, click **Create**, and copy the token. Vercel shows it
   only once.
5. On the Vercel card in **Settings → Connections**, paste the team
   ID, and the token as the API key.

Druks checks the token with
[`GET /v2/teams/{teamId}`](https://vercel.com/docs/rest-api/teams/get-a-team),
and shows the team slug. For HTTP 403, check the team scope and whether the token expired or was deleted. Replace the token if necessary.

## Access

The token acts as its creator and can change resources in every project of the selected team.
Avoid [Full Account access](https://vercel.com/docs/accounts/access-tokens#token-scoping-levels). That also grants access to the personal account and other teams.

[Vercel client](/clients/vercel)
