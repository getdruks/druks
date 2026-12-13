---
title: "Brevo"
description: "Connect a Brevo API key to keep contacts and send transactional email, and see what it reaches."
---

Druks has one Brevo service: `brevo`. It acts with one API key of your Brevo
account. It is in an installation when an enabled app uses it or
`[services.brevo]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

1. Brevo sends email only from a sender that you added and verified in Brevo.
   Add the address that your apps send from, as Brevo's guide to
   [senders and domains](https://developers.brevo.com/docs/getting-started-with-senders-and-domains)
   says.
2. On the [API keys](https://app.brevo.com/settings/keys/api) page of Brevo,
   click **Generate a new API key**, and name the key.
3. Choose **Restricted access**, and give the key only the
   [permissions](https://help.brevo.com/hc/en-us/articles/40158277171474-About-API-key-permissions)
   that your apps need:
   - **Read** on **Account**. Druks checks the key with it, so each key needs
     it.
   - **Read** on **Contacts** for `get_contact`, or **All** for
     `create_contact` and `update_contact`
   - **All** on **Transactional email** for `send_email`. **Read** sends no
     email.
4. Click **Generate**, and copy the key. Brevo shows the key once.
5. Paste the key as the API key on the Brevo card in **Settings → Connections
   → Services**.

Druks checks the key with
[`GET /v3/account`](https://developers.brevo.com/reference/get-account), and
the card shows the name of the company and the login email of the account.

When the account blocks unknown IP addresses, Brevo refuses each request from
an address that is not in its **Authorized IPs**. Add the address that Druks
sends from. See [IP security](https://developers.brevo.com/docs/ip-security).

## What the API key permits

The key acts on the whole account, with each permission of the key. A
permission covers each record of its kind: a key with **All** on **Contacts**
reads, changes, and deletes each contact of each list. Druks cannot narrow the
key to one list, or for an app, a step, or a request. So `brevo` gives no names
for `access`. Give the key only the permissions that your apps need.

A step of an App file that lists `brevo.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`api.brevo.com`, so the key never enters the box. The step sends the key in
the `api-key` header, as `-H "api-key: $BREVO_API_KEY"`.

## Brevo in a Python app

`Brevo.get_client()`, from `druks.services.brevo`, gives the client of the key.
It makes these calls of the
[Brevo API](https://developers.brevo.com/docs/getting-started). Each call sends
Brevo's JSON as it is, and returns Brevo's answer. A call names a contact by
its email or its id.

- `get_contact(identifier)`:
  [Get a contact's details](https://developers.brevo.com/reference/get-contact-info)
- `create_contact(body)`:
  [Create a contact](https://developers.brevo.com/reference/create-contact)
- `update_contact(identifier, body)`:
  [Update a contact](https://developers.brevo.com/reference/update-contact)
- `send_email(body, idempotency_key=...)`:
  [Send a transactional email](https://developers.brevo.com/reference/send-transac-email)

`create_contact` returns the `id` of the new contact. Brevo refuses a contact
that exists, unless `body` holds `"updateEnabled": True`. Then Brevo changes
the contact that exists, and the call returns an empty dict. `update_contact`
returns nothing. `listIds` in its body adds the contact to lists, and
`unlinkListIds` removes it from lists. So a step that updates a contact, or
creates one with `updateEnabled`, can run again.

The client sends only what `body` holds. It never sets `emailBlacklisted` or
`smsBlacklisted`, the blocklist state of a contact, for an app. But Brevo
removes the blocklist of a contact when an update changes its `EMAIL`
attribute, and the contact gets email again. Before an app changes the address
of a contact, it reads the contact with `get_contact`. When `emailBlacklisted`
is true, the app sends `{"emailBlacklisted": True}` in a second
`update_contact` after the change.

`send_email` sends an email with `htmlContent` and `textContent`, or with the
`templateId` of a template of the account and its `params`. It returns Brevo's
answer, which holds the `messageId` of the email. `idempotency_key` is a
`UUID`. The client sends it as `idempotencyKey` in the `headers` of the body, as
Brevo's guide to
[idempotency](https://developers.brevo.com/docs/heterogenous-versions-batch-emails)
says. Brevo sends one email for each key in 30 minutes. A send with a key that
Brevo had in the last 30 minutes raises `BrevoError` with the code
`duplicate_parameter`, and Brevo sends nothing. So give the same key each time
that a step sends the same email, such as
`uuid5(NAMESPACE_URL, f"welcome/{contact_id}")`. A step that runs again after
Brevo sent the email raises that error. After 30 minutes, the same key sends
the email again.

When Brevo refuses a request, the client raises `BrevoError`, from
`druks.services.brevo`. Its message names the request, and Brevo's status,
error code, and message. Its `status_code` and `code` hold the status and the
error code. `code` is empty when Brevo gives none. Brevo refuses a key that it
does not know with HTTP 401, and a call that the key has no permission for
with HTTP 403. See
[HTTP response codes](https://developers.brevo.com/docs/how-it-works). The
client sends each request once, so a 429 of the
[rate limits](https://developers.brevo.com/docs/api-limits) raises
`BrevoError` too. The contact calls allow 10 requests a second, and more on
the Professional and Enterprise plans.
