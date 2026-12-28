---
title: "Docusign"
---

## Connect an app of the account

1. In a Docusign developer account, open **Settings → Apps and Keys**, and add
   an app. See
   [Configure your app](https://developers.docusign.com/platform/configure-app).
   For an account in production, promote the integration key of the app to
   that account with Go-Live.
2. In the account, open **Settings → Apps and Keys**, and edit the app. Add and copy the secret key. Docusign shows it only once. Add the
   redirect URI `https://<dashboard-host>/api/oauth/callback`.
3. On the same page, copy the **API Account ID**, and the first part of the
   **Account Base URI**, such as `na3` for `https://na3.docusign.net`, or
   `demo` for `https://demo.docusign.net`.
4. On the Docusign card in **Settings → Connections**, paste the
   API Account ID, the server, the integration key of the app as the client ID,
   and the secret key as the client secret. For the server `demo`, enter
   `account-d.docusign.com` as the account server.
5. Each person signs in to Docusign in **Settings → Connections**.

Use only lowercase letters, digits and hyphens in the server field. The [API server](https://developers.docusign.com/platform/api-endpoint-base-paths) and OAuth account server must use the same environment.
Druks checks the [user’s account list](https://developers.docusign.com/platform/auth/reference/user-info/) against the configured account ID and API server. Both must match.

Druks requests `signature` and `extended` for [automatic renewal](https://developers.docusign.com/platform/auth/confidential-authcode-get-token). If renewal fails with `invalid_grant`, sign in again.

## Access

| Service | Host | Name in `access` | Scope of Docusign | What it permits |
| --- | --- | --- | --- | --- |
| `docusign` | `<server>.docusign.net` | `docusign.signature` | `signature` | The calls of the eSignature REST API |

The sign-in has the user’s eSignature permissions in the configured account.
A [YAML step](/build/yaml/access) uses `DOCUSIGN` as a placeholder. The proxy supplies the token only to the API server on the card.

[Docusign client](/clients/docusign)
