---
title: "Xero"
---

## Connect an app of yours

A Xero user makes the app in the Xero developer portal. See
[Getting started](https://developer.xero.com/faq/getting-started).

1. In the [Xero developer portal](https://developer.xero.com/app/manage), open
   **My Apps**, and create an app of the type **Web app**.
2. Give the app the redirect URI `https://<dashboard-host>/api/oauth/callback`.
3. Copy the **Client id** of the app, and generate a client secret. Xero shows
   the secret one time.
4. On the Xero card in **Settings → Connections**, paste the name
   of the organisation as Xero shows it, such as `Demo Company (Global)`, and
   the client ID and the client secret.
5. Each person signs in to Xero in **Settings → Connections**, and allows
   access to the organisation.

Druks requests `offline_access` to renew tokens, plus `openid`, `profile` and `email` to identify the user.
Exactly one [connected organization](https://developer.xero.com/documentation/guides/oauth2/tenants) must match the name on the card.
If no name matches, or several match, check the organization list in the error message.

Druks saves the matching ID as `tenant_id`. The Python client sends it with each request.
If a refresh fails with [`invalid_grant`](https://developer.xero.com/faq/oauth2), reconnect Xero.

## Access

| Service | Host | Name in `access` | Scope of Xero | What it permits |
| --- | --- | --- | --- | --- |
| `xero` | `api.xero.com` | `xero.read` | `accounting.contacts.read`, `accounting.invoices.read` | Read contacts and invoices |
| `xero` | `api.xero.com` | `xero.write` | `accounting.contacts`, `accounting.invoices` | Also create and change contacts, and create draft sales invoices |

The grant can cover multiple organizations, including those authorized earlier.
Python apps declare [scopes](/build/python/oauth) with `Xero.with_scopes(...)`.
Consent covers the combined requests of installed apps.
The [invoice scope](https://developer.xero.com/documentation/guides/oauth2/scopes/) can also change credit notes and quotes. Druks requests no payment scope.

A [YAML step](/build/yaml/access) gets `XERO` as a placeholder. The proxy supplies the token only for `api.xero.com`. Read `GET https://api.xero.com/connections` to find the intended organization ID. Send `-H "xero-tenant-id: <tenantId>"`.

[Xero client](/clients/xero)
