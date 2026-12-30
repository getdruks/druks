---
title: "Xero"
description: "Let people sign in to Xero, read contacts and invoices, and create draft sales invoices."
---

Druks has one Xero service: `xero`. It acts in one Xero organisation. Each
person signs in to Xero through an app that you make at Xero, and Druks acts as
that person. It is in an installation when an enabled app uses it or
`[services.xero]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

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

Each sign-in asks for `offline_access`, `openid`, `profile`, and `email`.
`offline_access` gives the refresh token. Druks reads the person with the
userinfo of Xero, `https://identity.xero.com/connect/userinfo`, which needs the
other three. The `sub` of the person names the sign-in, and Settings shows the
email. Druks then reads the organisations that the sign-in reaches with
[`GET /connections`](https://developer.xero.com/documentation/guides/oauth2/tenants),
and keeps on the sign-in the ID of the organisation that has the name of the
card, as `tenant_id`. Each call of Druks goes to `https://api.xero.com`, and
names that organisation in the header `xero-tenant-id`.

A sign-in can reach more than one organisation. The person can allow more than
one when Xero asks, and the sign-in also reaches each organisation that the
person allowed before. When no organisation of the sign-in has the name of the
card, or more than one has it, Druks stores no sign-in. Its message names each
organisation of the sign-in.

Druks refreshes the access token when a call needs it, and each refresh gives
a new refresh token, which Druks keeps. A refresh token that no call uses
expires. When Xero refuses a refresh with `invalid_grant`, Druks revokes the
sign-in, and the person signs in again in Settings. See
[OAuth 2.0 FAQs](https://developer.xero.com/faq/oauth2).

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Xero | What it permits |
| --- | --- | --- | --- | --- |
| `xero` | `api.xero.com` | `xero.read` | `accounting.contacts.read`, `accounting.invoices.read` | Read contacts and invoices |
| `xero` | `api.xero.com` | `xero.write` | `accounting.contacts`, `accounting.invoices` | Also create and change contacts, and create draft sales invoices |

A sign-in acts as its Xero user, in each organisation that it reaches. A Python
app asks for the scopes of its calls with `Xero.with_scopes(...)`, and the
consent asks for the scopes of each app of the installation. See
[Connect provider accounts (OAuth)](/writing-an-app#connect-provider-accounts-oauth).
`accounting.invoices` reads and changes invoices, and other records of sales
and purchases, such as credit notes and quotes. Druks asks for no scope of
payments, so a sign-in cannot pay an invoice. See
[Scopes](https://developer.xero.com/documentation/guides/oauth2/scopes/).

Xero replaces the scope `accounting.transactions` with granular scopes, such as
`accounting.invoices`. An app that you make since March 2, 2026, gets only
granular scopes. See
[Granular Scopes FAQs](https://developer.xero.com/faq/granular-scopes).

A step whose `access` names `xero.read` or `xero.write` gives its box the
sign-in of its record, as
[The sign-in in a box](/manifest-files#the-sign-in-in-a-box) says. The box
holds a placeholder in `XERO`, and the secrets proxy puts in a fresh access
token only on requests to `api.xero.com`. The step reads the ID of the
organisation from `GET https://api.xero.com/connections`, and sends it as
`-H "xero-tenant-id: <tenantId>"`.

## Xero in a Python app

`Xero.get_client(connection)`, from `druks.services.xero`, gives the client of
the sign-in `connection`, such as one of
`await Xero.list_for_account(account)`, in the organisation of the card. It
makes these calls of the
[Accounting API](https://developer.xero.com/documentation/api/accounting/overview).
Each call sends Xero's JSON as it is, and returns Xero's records:

- `list_tenants()`:
  [`GET /connections`](https://developer.xero.com/documentation/guides/oauth2/tenants),
  the organisations that the sign-in reaches
- `list_contacts(**params)`:
  [`GET /Contacts`](https://developer.xero.com/documentation/api/accounting/contacts)
- `list_invoices(**params)`:
  [`GET /Invoices`](https://developer.xero.com/documentation/api/accounting/invoices)
- `create_contact(contact, *, idempotency_key)`:
  [`PUT /Contacts`](https://developer.xero.com/documentation/api/accounting/contacts)
- `update_contact(contact_id, contact, *, idempotency_key)`:
  [`POST /Contacts/{ContactID}`](https://developer.xero.com/documentation/api/accounting/contacts)
- `create_draft_invoice(invoice, *, idempotency_key)`:
  [`PUT /Invoices`](https://developer.xero.com/documentation/api/accounting/invoices)

`list_contacts` and `list_invoices` take Xero's query parameters, such as
`searchTerm="Costa"` or `Statuses="DRAFT"`, and return each record that they
find. They read each page of the answer, 1,000 records at a time, and ask
`api.xero.com` for each page by its number. `list_invoices` returns sales
invoices and bills.

`create_draft_invoice` takes Xero's invoice. The invoice must name its contact
by `ContactID`, its `CurrencyCode`, and at least one line item, each with an
`AccountCode` and a `TaxType`. Xero gives a line item without a `TaxType` the
tax rate of its account. See
[Creating invoices](https://developer.xero.com/documentation/best-practices/data-integrity/creating-invoices/).
So the client refuses an invoice that leaves out one of them with `ValueError`,
and sends nothing. The client sets `Type` to `ACCREC`, a sales invoice, and
`Status` to `DRAFT`. It refuses another type or status. It has no call that
approves, sends, or pays an invoice. A person approves the draft in Xero.

Each write sends its `idempotency_key`, and Xero keeps the key for six minutes.
A write that runs again in that time, with the same key and the same body, gets
the answer of the first write, and Xero writes nothing. The same key with
another body raises `XeroError` with HTTP 400. After six minutes, Xero takes
the write as a new one: a create that runs again can create a second record,
and an update sets the same fields again. So give the same key each time that a
step writes the same record, such as a key made from the id of the order that
the invoice bills. See
[Idempotent requests](https://developer.xero.com/documentation/guides/idempotent-requests/idempotency/).

When Xero refuses a request, the client raises `XeroError`, from
`druks.services.xero`. Its message names the request, the HTTP status, and
Xero's error: its message, and the message of each validation error. See
[Response codes](https://developer.xero.com/documentation/api/http-response-codes).
The client sends a request again only after an HTTP 401, with a new token.
So a 429 of the
[rate limits](https://developer.xero.com/faq/limits) raises `XeroError` too.
