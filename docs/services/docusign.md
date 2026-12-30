---
title: "Docusign"
description: "Let people sign in to your Docusign account, and create, send and read envelopes."
---

Druks has one Docusign service: `docusign`. It acts in one Docusign account.
Each person signs in to Docusign through an app of the account, and Druks acts
as that person. It is in an installation when an enabled app uses it or
`[services.docusign]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

The card names the environment of the account. An account of the developer
environment has the server `demo`, and its people sign in at
`account-d.docusign.com`. An account in production has a server such as `na3`,
and its people sign in at `account.docusign.com`. A Docusign app starts in a
developer account. Go-Live copies its integration key to a production account,
but not its secret keys and redirect URIs. See
[Go-Live](https://developers.docusign.com/docs/esign-rest-api/go-live).

## Connect an app of the account

1. In a Docusign developer account, open **Settings → Apps and Keys**, and add
   an app. See
   [Configure your app](https://developers.docusign.com/platform/configure-app).
   For an account in production, promote the integration key of the app to
   that account with Go-Live.
2. In the account, open **Settings → Apps and Keys**, and edit the app. Add a
   secret key, and copy it: Docusign shows the secret key one time. Add the
   redirect URI `https://<dashboard-host>/api/oauth/callback`.
3. On the same page, copy the **API Account ID**, and the first part of the
   **Account Base URI**, such as `na3` for `https://na3.docusign.net`, or
   `demo` for `https://demo.docusign.net`.
4. On the Docusign card in **Settings → Connections**, paste the
   API Account ID, the server, the integration key of the app as the client ID,
   and the secret key as the client secret. For the server `demo`, enter
   `account-d.docusign.com` as the account server.
5. Each person signs in to Docusign in **Settings → Connections**.

The card takes only the first part of the Account Base URI: lowercase letters,
digits, and hyphens. It refuses the account server of the other environment.
Each call of the client goes to `https://<server>.docusign.net`, and each OAuth
request goes to the account server. See
[API endpoint base paths](https://developers.docusign.com/platform/api-endpoint-base-paths).
Druks reads the accounts of the person with
[`GET /oauth/userinfo`](https://developers.docusign.com/platform/auth/reference/user-info/).
Druks stores no sign-in when the person has no account with the API Account ID
of the card, or when the base URI of that account is not on the server of the
card. Else the `sub` of the person names the sign-in, and Settings shows the
email.

Each sign-in asks for the scopes `signature` and `extended`, and Druks
refreshes the access token when a call needs it. With `extended`, each refresh
gives a new refresh token, so the sign-in lasts while calls use it. When
Docusign refuses a refresh with `invalid_grant`, Druks revokes the sign-in, and
the person signs in again in Settings. See
[Confidential Authorization Code Grant](https://developers.docusign.com/platform/auth/confidential-authcode-get-token).

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Docusign | What it permits |
| --- | --- | --- | --- | --- |
| `docusign` | `<server>.docusign.net` | `docusign.signature` | `signature` | The calls of the eSignature REST API |

A sign-in acts as its Docusign user, in the account of the card. It can do what
that user can do in the account. Docusign has no narrower scope for the
eSignature REST API.

A step whose `access` names `docusign.signature` gives its box the sign-in of
its record, as [The sign-in in a box](/manifest-files#the-sign-in-in-a-box)
says. The box holds a placeholder in `DOCUSIGN`, and the secrets proxy puts in
a fresh access token only on requests to the server of the card under
`docusign.net`, such as `na3.docusign.net`.

## Docusign in a Python app

`Docusign.get_client(connection)`, from `druks.services.docusign`, gives the
client of the sign-in `connection`, such as one of
`await Docusign.list_for_account(account)`. It makes these calls of the
[eSignature REST API](https://developers.docusign.com/docs/esign-rest-api/),
version 2.1, in the account of the card. Each call sends Docusign's JSON as it
is, and returns Docusign's answer:

- `create_envelope(envelope, *, transaction_id)`:
  [Envelopes: create](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/create/),
  as a draft
- `send_envelope(envelope_id)`:
  [Envelopes: update](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/update/),
  with the status `sent`
- `get_envelope(envelope_id)`:
  [Envelopes: get](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/get/)
- `read_document(envelope_id, document_id="combined")`:
  [EnvelopeDocuments: get](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopedocuments/get/),
  which returns the bytes of the file

`create_envelope` takes an envelope with its documents, recipients, and tabs,
or with a template and its roles. The client sends it with the status
`created`, whatever status the envelope names, so Docusign keeps it as a draft
and sends it to nobody. It sends `transaction_id` as the `transactionId` of the
envelope, which Docusign keeps for seven days. Before it creates the envelope,
the client lists the envelopes with that ID, with
[Envelopes: listStatusChanges](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/liststatuschanges/),
and returns the one that it finds. So a create that runs again in those seven
days, after an uncertain result, returns the first draft. Give the same
`transaction_id` each time that a step creates the same envelope, such as an ID
made from the id of the contract.

`send_envelope` reads the envelope first, and sends it only when its status is
`created`. Else it returns the envelope as it is, so a send that runs again
does not send the envelope again. `get_envelope` returns the envelope with the
`status` that Docusign gives it. Druks keeps no status of its own.
`read_document` with `combined` returns each document of the envelope in one
PDF.

When Docusign refuses a request, the client raises `DocusignError`, from
`druks.services.docusign`. Its message names the request, the HTTP status, and
Docusign's error: its `errorCode` and its `message`. The client sends a request
again only after an HTTP 401, with a new token.
