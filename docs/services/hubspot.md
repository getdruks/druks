---
title: "HubSpot"
---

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
   **Settings → Connections**.

An existing [private app token](https://developers.hubspot.com/docs/apps/legacy-apps/private-apps/overview) also works with those scopes.

Druks checks the key with a read of one contact,
[`GET /crm/objects/2026-09/contacts`](https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/get-contacts).
When you rotate the key, HubSpot makes a new key and expires the old one. Paste
the new key on the card before the old key expires.

## Access

Each scope applies to all records of that type in the HubSpot account.

[HubSpot client](/clients/hubspot)
