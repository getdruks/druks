---
title: "Pipedrive"
---

## Connect an API token

Each user has a separate API token for each company.

1. Sign in to Pipedrive as the user whose access your apps need.
2. Click the name of the account at the top right, then **Company settings** →
   **Personal preferences** → **API**, and copy the API token. See
   [How to find the API token](https://pipedrive.readme.io/docs/how-to-find-the-api-token).
3. Find the company domain: the name before `.pipedrive.com` in the address of
   your company in Pipedrive, such as `acme` for `https://acme.pipedrive.com`.
   See
   [How to get the company domain](https://pipedrive.readme.io/docs/how-to-get-the-company-domain).
4. Paste the company domain, and the API token as the API key, on the Pipedrive
   card in **Settings → Connections**.

Druks verifies the token with [`GET /api/v1/users/me`](https://developers.pipedrive.com/docs/api/v1/Users#getCurrentUser) on the configured domain.
The company must match. Check the company name and user email on the service page.
If you regenerate the token, replace it on the card to avoid HTTP 401 errors.

## Access

The [token](https://pipedrive.readme.io/docs/core-api-concepts-authentication) grants all of this user’s access in that company.
Choose a user with only the permissions your apps need.

In a YAML step, use `secrets: [pipedrive.api_key]`. The sandbox gets `PIPEDRIVE_COMPANY_DOMAIN` and an API key placeholder.
Use `-H "x-api-token: $PIPEDRIVE_API_KEY"`. The proxy supplies the real token only for the configured company host.

[Pipedrive client](/clients/pipedrive)
