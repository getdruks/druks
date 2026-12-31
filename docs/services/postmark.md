---
title: "Postmark"
---

## Connect a server API token

1. In Postmark, create a server for Druks, or open one. A **Sandbox** server
   accepts each email and delivers none, so use one to test an app. A **Live**
   server delivers. Postmark fixes the type when it creates the server. See
   [Server sandbox mode](https://postmarkapp.com/developer/user-guide/sandbox-mode/server-sandbox-mode).
2. On the **Sender Signatures** page, add the address that your apps send from
   and confirm it, or verify its whole domain. Postmark sends only from a
   confirmed address or an address of a verified domain. See
   [Adding sender signatures](https://postmarkapp.com/support/article/adding-sender-signatures).
3. On the **API Tokens** tab of the server, copy a Server API token. Paste it
   as the API key on the Postmark card in **Settings → Connections**. Do not paste the Account API token, which acts on each server
   and each sender signature of the account. See
   [Account and server API tokens](https://postmarkapp.com/support/article/1008-what-are-the-account-and-server-api-tokens).

Druks checks the token with
[`GET /server`](https://postmarkapp.com/developer/api/server-api#get-server),
and the card shows the name of the server and its delivery type, `Live` or
`Sandbox`. Postmark refuses an Account API token on this call with ErrorCode
10, so the card refuses it too.

## Access

Use a dedicated server. Its token can send email through every message stream, read messages and bounces, and change templates, streams and server settings.

[Postmark client](/clients/postmark)
