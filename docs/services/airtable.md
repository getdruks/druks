---
title: "Airtable"
---

## Connect a personal access token

Use an account that collaborates on every base your app needs.

1. In Airtable's [developer hub](https://airtable.com/create/tokens), click
   **Create token**, and name the token. Airtable shows the name in the
   revision history of each record that the token changes.
2. Add the scopes that your apps need:
   - `data.records:read` for `list_records`
   - `data.records:write` for `create_records` and `update_records`
   - `schema.bases:read` for `list_bases` and `list_tables`
3. Under **Access**, add each base that an app uses, and no other base.
4. Create the token, and copy it. Airtable shows it only once. Paste it as the
   API key on the Airtable card in **Settings → Connections**.

Druks checks the token with
[`GET /v0/meta/whoami`](https://airtable.com/developers/web/api/get-user-id-scopes),
which requires no scopes. Use a personal access token. Airtable has retired account API keys.

## Access

The token can use only the selected bases and scopes, within the creator’s permissions.
Changes in the developer hub apply without a change in Druks. Enterprise admins can set an expiry date.
If Airtable returns HTTP 401 after you regenerate a token, replace it on the card.

[Airtable client](/clients/airtable)
