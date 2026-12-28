---
title: "Zendesk"
---

## Connect an OAuth client

Choose a Zendesk user who can see only the tickets Druks needs. All runs and the watcher use that account. Zendesk names it as the author of ticket changes.

1. As a Zendesk admin, open **Admin Center → Apps and integrations → APIs → OAuth clients**. Add a **Confidential** client.
2. Append `/api/oauth/callback` to the dashboard address in [`urls.endpoint`](/operate/network#choose-addresses-in-druks-toml). Register that exact redirect URL.
   - [Local test](https://developer.zendesk.com/documentation/authentication/refresh-token/) — `http://127.0.0.1:8001/api/oauth/callback`
   - Server — `https://<dashboard-host>/api/oauth/callback`
3. Leave **Allowed scopes** empty or include both `read` and `tickets:write`. Save and copy the **Secret**. Zendesk shows it once.
4. As a Druks admin, open **Settings → Connections → Zendesk**. Enter the subdomain (`acme` for `acme.zendesk.com`), **Identifier** as client ID and **Secret** as client secret.
5. Select **Continue to Zendesk**. Sign in as the chosen user and authorize access. Check the name, email and role on the card.

Druks [renews tokens](https://developer.zendesk.com/api-reference/ticketing/oauth/grant_type_tokens/) automatically. For `invalid_grant`, select **Reconnect**. **Disconnect** removes access in Druks. Revoke access in Zendesk separately.

## Access

- `read` permits searches across all records the user can read.
- `tickets:write` permits ticket creation and changes.

[Zendesk — Watch new tickets](/recipes/zendesk-watch-new-tickets) · [Zendesk client](/clients/zendesk)
