---
title: "Salesforce"
---

## Connect an external client app

A Salesforce admin creates an [external client app](https://developer.salesforce.com/docs/platform/sfdx-dev/guide/sfdx-dev-auth-eca.html).

1. In Setup, open **External Client App Manager**, and click **New External
   Client App**. Name the app, and set **Distribution State** to **Local**.
2. Under **API (Enable OAuth Settings)**, select **Enable OAuth**. Add the
   callback URL `https://<dashboard-host>/api/oauth/callback`, and select the
   OAuth scopes `api`, `refresh_token, offline_access`, `openid`, and
   `id, profile, email, address, phone`. Create the app.
3. On the **Settings** tab of the app, under **OAuth Settings**, click
   **Consumer Key and Secret**, and copy the consumer key and the consumer
   secret.
4. On the Salesforce card in **Settings → Connections**, paste the
   My Domain name of the org, such as `acme` for
   `https://acme.my.salesforce.com`, the consumer key as the client ID, and the
   consumer secret as the client secret.
5. Each person logs in to Salesforce in **Settings → Connections**.

Use lowercase letters, digits and single hyphens for My Domain. For a sandbox, use `<org>--<name>.sandbox`.
Druks uses `https://<My Domain>.my.salesforce.com` for OAuth and API requests. The [user identity](https://help.salesforce.com/s/articleView?id=sf.remoteaccess_using_userinfo_endpoint.htm&type=5) must match this organization.

If the Salesforce session expires in under an hour, requests can return HTTP 401 `INVALID_SESSION_ID` before Druks [refreshes the token](https://developer.salesforce.com/docs/platform/mobile-sdk/guide/oauth-refresh-token-flow.html).
If refresh returns `invalid_grant`, sign in again.

## Access

The [`api` scope](https://developer.salesforce.com/docs/platform/mobile-sdk/guide/oauth-scope-parameter-values.html) covers objects, fields and records available to the user through their profile, permission sets and sharing rules.

A [YAML step](/build/yaml/access) with `salesforce.api` gets a placeholder in `SALESFORCE`. The proxy supplies the token only for the configured My Domain.

[Salesforce client](/clients/salesforce)
