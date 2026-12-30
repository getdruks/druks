---
title: "Salesforce"
description: "Let people log in to your Salesforce org, and query and write its records."
---

Druks has one Salesforce service: `salesforce`. It acts in one Salesforce org.
Each person logs in to Salesforce through an external client app of the org,
and Druks acts as that person. It is in an installation when an enabled app
uses it or `[services.salesforce]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

The card takes the My Domain of a production org, such as `acme`, or of a
sandbox, such as `acme--uat.sandbox` for
`https://acme--uat.sandbox.my.salesforce.com`. A Developer Edition org has an
address of another form, so the card does not take it. See
[My Domain URL Formats](https://developer.salesforce.com/docs/atlas.en-us.identityImplGuide.meta/identityImplGuide/domain_name_app_url_changes.htm).

## Connect an external client app

A Salesforce admin creates the app. Since Spring '26, an org needs Salesforce
Support to create a new connected app, and Salesforce recommends an external
client app instead. See
[Authorization Through External Client Apps or Connected Apps and OAuth 2.0](https://developer.salesforce.com/docs/platform/api-rest/guide/intro-oauth-and-connected-apps.html)
and
[Create an External Client App in Your Org](https://developer.salesforce.com/docs/platform/sfdx-dev/guide/sfdx-dev-auth-eca.html).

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

The card takes only the My Domain name: lowercase letters, digits, and single
hyphens, and for a sandbox `--`, the name of the sandbox, and `.sandbox`. Each
OAuth request and each call of Druks goes to
`https://<My Domain>.my.salesforce.com`, and never to an address of the token
answer. Druks reads the person with the
[userinfo](https://help.salesforce.com/s/articleView?id=sf.remoteaccess_using_userinfo_endpoint.htm&type=5)
of the org, which needs `openid`, `profile`, and `email`. The org answers only
a token of its own, so Druks stores no sign-in of another org. The `user_id`
of the person names the sign-in, and Settings shows the email.

Druks keeps the refresh token of each sign-in, and gets a new access token when a
call needs one. An access token lasts as long as the session timeout in
Salesforce, and Druks counts one hour for each access token. So keep the
session timeout at one hour or more. Else a call from a box can get HTTP 401
`INVALID_SESSION_ID` before Druks gets a new token. See
[OAuth 2.0 Refresh Token Flow](https://developer.salesforce.com/docs/platform/mobile-sdk/guide/oauth-refresh-token-flow.html).
When Salesforce refuses a refresh with `invalid_grant`, Druks revokes the
sign-in, and the person logs in again in Settings.

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Salesforce | What it permits |
| --- | --- | --- | --- | --- |
| `salesforce` | `<My Domain>.my.salesforce.com` | `salesforce.api` | `api` | The data of the user, through the APIs of Salesforce |

A sign-in acts as its Salesforce user. It reaches each object, field, and
record that the profile, the permission sets, and the sharing of that user
reach. Each sign-in also asks for `refresh_token`, which gives the refresh
token, and for `openid`, `profile`, and `email`, which the userinfo needs. See
[Scope Parameter Values](https://developer.salesforce.com/docs/platform/mobile-sdk/guide/oauth-scope-parameter-values.html).

A step whose `access` names `salesforce.api` gives its box the sign-in of its
record, as [The sign-in in a box](/manifest-files#the-sign-in-in-a-box) says.
The box holds a placeholder in `SALESFORCE`, and the secrets proxy puts in a
fresh access token only on requests to the My Domain of the card, such as
`acme.my.salesforce.com`.

## Salesforce in a Python app

`Salesforce.get_client(connection)`, from `druks.services.salesforce`, gives
the client of the sign-in `connection`, such as one of
`await Salesforce.list_for_account(account)`. Each call names version 68.0
of the
[REST API](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/intro_rest.htm),
the version of the Winter '27 release, and returns Salesforce's answer:

- `query(soql, *, max_records=2000)`:
  [Execute a SOQL Query](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_query.htm)
- `get_record(sobject, record_id, fields=None)`:
  [Get Records Using sObject Rows](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_sobject_retrieve_get.htm)
- `create_record(sobject, fields)`:
  [Create a Record](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_sobject_create.htm)
- `update_record(sobject, record_id, fields)`:
  [Update Records Using sObject Rows](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_sobject_retrieve_patch.htm)
- `upsert_record(sobject, external_id_field, external_id, fields)`:
  [Insert or Update (Upsert) a Record Using an External ID](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_upsert.htm)

`sobject` is the API name of an object, such as `Contact`. `fields` holds the
fields of a record by their API names, such as `{"StageName": "Closed Won"}`.

`query` takes a query of SOQL, such as
`SELECT Id, Name FROM Contact WHERE Email = 'bea@example.com' LIMIT 10`, and
returns each record that it finds. It reads each page of the answer. When the
query finds more than `max_records` records, `query` raises `SalesforceError`
before it reads a second page. So bound the query with `LIMIT`, or give the
most records that the step takes. For the next page, the client sends the query
locator of the last page to the host of the org. It does not follow an address
that an answer names. `get_record` with `fields`, such as `["Name", "Email"]`,
returns only those fields of the record.

Salesforce documents no idempotency key for a create. A create that runs again
creates another record. So when a step can run again, write the record with
`upsert_record` and a field that Salesforce marks as an external ID, such as
the ID of the record in your own system. An upsert that runs again finds the
record that the first one created, and sets the same fields again. Its answer
holds the ID of the record and `created`. An update that runs again sets the
same fields again.

When Salesforce refuses a request, the client raises `SalesforceError`, from
`druks.services.salesforce`. Its message names the request, the HTTP status,
and the code and the message of each error of Salesforce. See
[Status Codes and Error Responses](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/errorcodes.htm).
Salesforce refuses a field that the field-level security of the user hides
with HTTP 400. When more than one record has the external ID of an upsert,
Salesforce answers HTTP 300, and the message quotes those records. The client
sends a request again only after an HTTP 401, with a new token. So HTTP 403
`REQUEST_LIMIT_EXCEEDED`, which says that the org used up its API requests,
raises `SalesforceError` too.
