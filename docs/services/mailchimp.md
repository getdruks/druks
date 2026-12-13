---
title: "Mailchimp"
description: "Connect an API key of your Mailchimp account, and see what it reaches."
---

Druks has one Mailchimp service: `mailchimp`. It acts with one API key of your
Mailchimp account. It is in an installation when an enabled app uses it or
`[services.mailchimp]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an API key

A user with the role Manager, Admin, or Owner creates the
[API key](https://mailchimp.com/help/about-api-keys/) in Mailchimp. An Author
or a Viewer cannot.

1. In Mailchimp, click your profile icon and choose **Profile**. Click the
   **Extras** drop-down, then choose **API keys**.
2. Under **Your API Keys**, click **Create A Key**. Name the key, such as
   `druks`, and click **Generate Key**.
3. Click **Copy Key to Clipboard**. Mailchimp shows the key only once.
4. Paste the key as the API key on the Mailchimp card in
   **Settings → Connections → Services**.

Druks checks the key with
[`GET /3.0/`](https://mailchimp.com/developer/marketing/api/root/list), and the
card shows the name of the account and the role of the user who created the
key, such as `manager`.

A key that Mailchimp makes on or after June 22, 2026 expires one year after
Mailchimp makes it. Paste a new key on the card before the old key expires.
When an admin removes the user from the account, Mailchimp removes each key of
the user too.

## What the API key permits

The key acts as the user who created it, with each permission of the
[role](https://mailchimp.com/help/manage-user-levels-in-your-account/) of the
user, in the whole account. With the key of a Manager, a caller adds and
changes the contacts of each audience, and creates, changes, and sends each
campaign. When an admin changes the role of the user, the reach of the key
changes with it. Mailchimp gives no key with less: a key cannot be read-only or
reach only some endpoints. See
[API keys](https://mailchimp.com/developer/marketing/api-concepts/authentication/api-keys).
Druks cannot narrow the key for an app, a step, or a request, so `mailchimp`
gives no names for `access`.

A step of an App file that lists `mailchimp.api_key` in `secrets` holds the
whole reach of the key, a send of a campaign included. The secrets proxy puts
in the key only on requests to `api.mailchimp.com`, so the key never enters the
box. The step sends the key as a bearer token.

## Mailchimp in a Python app

`Mailchimp.get_client()`, from `druks.services.mailchimp`, gives the client of
the key. It makes these calls of the
[Marketing API](https://mailchimp.com/developer/marketing/api-concepts/api-structure).
Each call sends Mailchimp's JSON as it is, and returns Mailchimp's answer. The
API calls an audience a list, and its id `list_id`.

- `list_audiences(params=None)`:
  [Get lists info](https://mailchimp.com/developer/marketing/api/lists/list),
  where `params` holds Mailchimp's query parameters
- `get_member(list_id, email_address)`:
  [Get member info](https://mailchimp.com/developer/marketing/api/lists/members/get-member)
- `upsert_member(list_id, email_address, body=None, *, status_if_new)`:
  [Add or update list member](https://mailchimp.com/developer/marketing/api/lists/members/upsert-member)
- `set_member_tags(list_id, email_address, body)`:
  [Add or remove member tags](https://mailchimp.com/developer/marketing/api/lists/members/create-member-tag)
- `create_campaign(body)`:
  [Add campaign](https://mailchimp.com/developer/marketing/api/campaigns/create)
- `update_campaign(campaign_id, body)`:
  [Update campaign settings](https://mailchimp.com/developer/marketing/api/campaigns/update)
- `set_campaign_content(campaign_id, body)`:
  [Set campaign content](https://mailchimp.com/developer/marketing/api/campaigns/upsert-content)

`list_audiences` reads each page of 1000 audiences, and returns them in order.

A call on a member takes its email address. The client names the member by
the MD5 hash of the address in lower case, as Mailchimp does. So
`Ana@Example.com` and `ana@example.com` are one member.

`upsert_member` adds a member that the audience does not hold with the status
`status_if_new`, which each call names. On an audience with double opt-in, give
`pending`, and Mailchimp sends the confirmation email. See
[Import and export contacts](https://mailchimp.com/developer/marketing/build/quickstarts/import-and-export-contacts).
The client sends no `status`, so a member that the audience holds keeps its
status: an unsubscribed member stays unsubscribed. Put `status` in `body` only
to change the status of a member.

`set_member_tags` adds each tag of `body` with the status `active`, and removes
each tag with the status `inactive`. Mailchimp makes a tag that does not exist.

The client has no call that sends or schedules a campaign. A person sends the
campaign from Mailchimp.

Mailchimp takes no idempotency key. An upsert, a change of tags, an update, and
a change of content that run again set the same values, so a step that makes
them can run again. A `create_campaign` that runs again makes a second
campaign. So create the campaign in a step of its own with no `retries`. When
the step gets no answer, the campaign can be in Mailchimp.

When Mailchimp refuses a request, the client raises `MailchimpError`, from
`druks.services.mailchimp`. Its message names the request, and Mailchimp's
status, error title, and detail. Mailchimp refuses a call with HTTP 403 when
the role of the user does not permit it. The client sends each request once,
so a 429 raises `MailchimpError` too. Mailchimp runs at most 10 requests of a
user at a time. See [Errors](https://mailchimp.com/developer/marketing/api-concepts/errors).
