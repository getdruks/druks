---
title: "QuickBooks Online"
description: "Let people connect a QuickBooks Online company, read its records, and prepare estimates."
---

Druks has one QuickBooks Online service: `quickbooks`. It acts in one
QuickBooks Online company, through the Accounting API. Each person connects the
company through an app of the Intuit Developer portal, and Druks acts as that
person. It is in an installation when an enabled app uses it or
`[services.quickbooks]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an app of Intuit

You make the app on the Intuit Developer portal. See
[Get the Client ID and Client Secret for your app](https://developer.intuit.com/app/developer/qbo/docs/get-started/get-client-id-and-client-secret)
and
[Set up OAuth 2.0](https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/oauth-2.0).

1. On the [Intuit Developer portal](https://developer.intuit.com/), create an
   app with the scope `com.intuit.quickbooks.accounting`.
2. Open **My Hub → App dashboard**, then the app, then **Keys and
   credentials**. For a company in production, choose **Production**, and fill
   in the Production Key questionnaire: Intuit shows the Production keys after
   it approves the questionnaire. For a sandbox company, choose
   **Development**.
3. Add the redirect URI `https://<dashboard-host>/api/oauth/callback` to the
   app.
4. Turn on **Show credentials**, and copy the **Client ID** and the **Client
   secret**.
5. Find the company ID of the QuickBooks company: in QuickBooks, press
   Ctrl + Alt + ?, or Control + Option + ? on a Mac. See
   [Find your QuickBooks Online company ID](https://quickbooks.intuit.com/learn-support/en-us/help-article/customer-company-settings/find-quickbooks-online-company-id/L7lp8O9yU_US_en_US).
6. On the QuickBooks Online card in **Settings → Connections**,
   paste the company ID, the client ID and the client secret. For a sandbox
   company, enter `sandbox-quickbooks.api.intuit.com` as the API host.
7. Each person connects the company in **Settings → Connections**: they sign
   in to Intuit, and give the app access to that company.

The API host is `quickbooks.api.intuit.com` for a company in production, the
default, or `sandbox-quickbooks.api.intuit.com` for a sandbox company. The
card refuses another host. Each call of Druks goes to the API host. The OAuth
endpoints are the same for both, and Druks reads the person from the userinfo
of the same environment: `accounts.platform.intuit.com` or
`sandbox-accounts.platform.intuit.com`. See
[Add OpenID Connect to OAuth 2.0](https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/openid-connect).

Each sign-in asks for `openid`, `profile`, and `email`, which the userinfo
needs. The `sub` of the person names the sign-in, and Settings shows the email.
Druks then reads the
[CompanyInfo](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/companyinfo)
of the company of the card, and the sign-in keeps its name. A sign-in reaches
only the company that the person gave access to. When that is another company,
QuickBooks refuses the read, and Druks stores no sign-in.

Druks refreshes the access token when a call needs it, and keeps the new
refresh token that a refresh gives. When Intuit refuses a refresh with
`invalid_grant`, Druks revokes the sign-in, and the person connects the company
again in Settings. See
[Token refresh error codes](https://developer.intuit.com/app/developer/qbo/docs/develop/troubleshooting/oauth-errors).

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Intuit | What it permits |
| --- | --- | --- | --- | --- |
| `quickbooks` | The API host | `quickbooks.accounting` | `com.intuit.quickbooks.accounting` | Read and change each record of the accounting data of the company |

A sign-in acts as its Intuit user, in the company of the card.
`com.intuit.quickbooks.accounting` is the one scope of the Accounting API. It
reads and changes each record of the accounting data of the company, not only
estimates. Intuit has no read-only scope for it, so Druks cannot make a token
that only reads. See
[Scopes](https://developer.intuit.com/app/developer/qbo/docs/learn/scopes).

A step whose `access` names `quickbooks.accounting` gives its box the sign-in
of its record, as [The sign-in in a box](/manifest-files#the-sign-in-in-a-box)
says. The box holds a placeholder in `QUICKBOOKS`, and the secrets proxy puts
in a fresh access token only on requests to the API host. The step asks for
JSON with `-H "Accept: application/json"`.

## QuickBooks Online in a Python app

`Quickbooks.get_client(connection)`, from `druks.services.quickbooks`, gives
the client of the sign-in `connection`, such as one of
`await Quickbooks.list_for_account(account)`. It makes these calls of the
[Accounting API](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api),
and returns the entities of Intuit's answer:

- `list_entities(entity, where="")`: a
  [query](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api/data-queries)
  of each entity, such as `Estimate`, that `where` finds
- `list_customers(where="")`: a query of
  [Customer](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/customer)
- `list_invoices(where="")`: a query of
  [Invoice](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/invoice)
- `get_item(item_id)`: a read of an
  [Item](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/item)
- `create_estimate(estimate, *, request_id)`: a create of an
  [Estimate](https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/estimate)
- `update_estimate(estimate_id, changes, *, sync_token, request_id)`: a
  [sparse update](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api)
  of an Estimate

Each call names minor version 75, the latest. See
[Minor versions](https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api/minor-versions).

A query takes the WHERE clause of Intuit's query language, such as
`Active = true` or `Balance > '0'`. With no clause, it returns each entity of
its kind. The client reads each page of the answer, and returns each entity
that the query finds. It writes the paging itself, so `where` holds no
`STARTPOSITION` or `MAXRESULTS`.

`create_estimate` takes Intuit's JSON of an Estimate, such as
`{"CustomerRef": {"value": "58"}, "CurrencyRef": {"value": "USD"}, "Line": [...]}`,
and sends it as it is. The client adds no currency and no tax. For them, see
[Manage multiple currencies](https://developer.intuit.com/app/developer/qbo/docs/workflows/manage-multiple-currencies)
and
[Calculate sales tax](https://developer.intuit.com/app/developer/qbo/docs/workflows/calculate-sales-tax).
`update_estimate` sets the fields of `changes`, such as
`{"ExpirationDate": "2027-01-31"}`, and keeps the other fields of the
estimate. The client writes only estimates: no invoice and no payment.

`sync_token` is the `SyncToken` of the estimate as the caller read it, such as
in the answer of `create_estimate`. QuickBooks refuses the update with Stale
Object Error, code 5010, when the estimate changed since. Read the estimate
again with `list_entities("Estimate", "Id = '177'")` before you update it
again. See
[Stale Object Error](https://developer.intuit.com/app/developer/qbo/docs/develop/troubleshooting/handling-common-errors).

Each write takes a `request_id`, which the client sends as Intuit's
`requestid`. QuickBooks knows a request that comes again with the same request
ID, and sends the answer of the first, so a write that runs again changes
nothing more. A request ID must be unique among the requests to the company.
So give each write its own ID, and the same ID each time that a step makes
that write, such as an ID made from the run and the estimate. See
[Request ID](https://developer.intuit.com/app/developer/qbo/docs/learn/learn-basic-field-definitions).

When Intuit refuses a request, the client raises `QuickbooksError`, from
`druks.services.quickbooks`. Its message names the request, and the message,
the code, and the detail, when Intuit gives one, of each error of Intuit's
fault. Intuit answers some
faults with HTTP 200, and the client raises them too. See
[Error codes](https://developer.intuit.com/app/developer/qbo/docs/develop/troubleshooting/error-codes).
The client sends a request again only after an HTTP 401, with a new token.
So a refusal of the
[limits](https://developer.intuit.com/app/developer/qbo/docs/learn/limits-and-throttles)
raises `QuickbooksError` too.
