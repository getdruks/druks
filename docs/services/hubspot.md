---
title: "HubSpot"
description: "Connect a service key of HubSpot, and see what it reaches."
---

Druks has one HubSpot service: `hubspot`. It acts with one service key of your
HubSpot account. It is in an installation when an enabled app uses it or
`[services.hubspot]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a service key

A super admin, or a user with the **Developer tools access** permission,
creates the
[service key](https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/account-service-keys)
in HubSpot.

1. In HubSpot, go to **Development**, then **Keys** → **Service keys**, and
   click **Create service key**.
2. Name the key. Click **Add new scope**, and select the scopes that your apps
   need:
   - `crm.objects.contacts.read` for `search_contacts` and `get_contact`. Druks
     checks the key with it, so each key needs it.
   - `crm.objects.companies.read` for `search_companies` and `get_company`
   - `crm.objects.deals.read` and `crm.objects.deals.write` for `create_deal`,
     `update_deal`, and `associate_deal`. Add them only when an app makes or
     changes deals.
3. Click **Create**. Under the key, click **Show**, then **Copy**.
4. Paste the key as the API key on the HubSpot card in
   **Settings → Connections → Services**.

HubSpot no longer lets you create a
[legacy private app](https://developers.hubspot.com/docs/apps/legacy-apps/private-apps/overview).
The access token of a legacy private app that you already have works on the
card too, with the same scopes.

Druks checks the key with a read of one contact,
[`GET /crm/objects/2026-09/contacts`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/get-contacts).
When you rotate the key, HubSpot makes a new key and expires the old one. Paste
the new key on the card before the old key expires.

## What the service key permits

The key reaches each record of each object that its scopes name, in the whole
HubSpot account. Druks cannot narrow it for an app, a step, or a request,
because the scopes of a key are fixed in HubSpot. So `hubspot` gives no names
for `access`. Give the key only the scopes that your apps need.

A step of an App file that lists `hubspot.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.hubapi.com`, so the key never enters the box.

## HubSpot in a Python app

`Hubspot.get_client()`, from `druks.services.hubspot`, gives the client of the
key. It makes these calls of the
[HubSpot API](https://developers.hubspot.com/docs/api-reference/latest/overview),
version `2026-09`. Each call sends HubSpot's JSON as it is, and returns
HubSpot's answer:

- `search_contacts(body)`:
  [Search for contacts](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/search/search-contacts)
- `search_companies(body)`:
  [Search for companies](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/companies/search/search-companies)
- `get_contact(contact_id, properties=())`:
  [Retrieve a contact](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/get-contact)
- `get_company(company_id, properties=())`:
  [Retrieve a company](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/companies/get-company)
- `create_deal(body)`:
  [Create a deal](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/deals/create-deal)
- `update_deal(deal_id, body)`:
  [Update a deal](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/deals/update-deal)
- `associate_deal(deal_id, object_type, object_id, types)`:
  [Associate records](https://developers.hubspot.com/docs/api-reference/latest/crm/associations/associate-records/update-association-labeled),
  where `object_type` is `contacts` or `companies`

`search_contacts` and `search_companies` read each page of 200 records, and
return the results in order. HubSpot finds at most 10,000 records for one
search, and refuses the page after them, so narrow a search that finds more.
A record holds HubSpot's default properties, unless `properties` in `body`
names others. `get_contact` and `get_company` return each property that
`properties` names. HubSpot gives `None` for a property with no value, and
leaves out a name that is not a property.

Each association names its type, in `associations` of `create_deal` and in
`types` of `associate_deal`. A type goes from the deal, such as `3` for Deal to
contact and `341` for Deal to company. See the
[association types](https://developers.hubspot.com/docs/api-reference/latest/crm/associations/associate-records/guide#association-type-id-values).

HubSpot takes no idempotency key. A create that runs again makes a second deal.
To refuse the second deal, give deals a
[property with unique values](https://developers.hubspot.com/docs/api-reference/latest/crm/properties/guide#create-unique-identifier-properties),
such as the id of the order in your app, and set it in each create. HubSpot
refuses a deal with a value that another deal holds. A step that runs again
after HubSpot made the deal then raises `HubspotError`, and HubSpot keeps one
deal. Do not set `retries` on a step that creates a deal with no such property.

When HubSpot refuses a request, the client raises `HubspotError`, from
`druks.services.hubspot`. Its message names the request, and HubSpot's status
and message. The client sends each request once, so a 429 of the
[rate limits](https://developers.hubspot.com/docs/developer-tooling/platform/usage-guidelines)
raises `HubspotError` too. A search allows five requests a second for the
account. After a 401, paste the current key on the card.
