---
title: "Postmark"
description: "Connect a server API token of Postmark to send email, and see what it permits."
---

Druks has one Postmark service: `postmark`. It sends email with the server API
token of one Postmark server. It is in an installation when an enabled app uses
it or `[services.postmark]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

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
   as the API key on the Postmark card in **Settings → Connections →
   Services**. Do not paste the Account API token, which acts on each server
   and each sender signature of the account. See
   [Account and server API tokens](https://postmarkapp.com/support/article/1008-what-are-the-account-and-server-api-tokens).

Druks checks the token with
[`GET /server`](https://postmarkapp.com/developer/api/server-api#get-server),
and the card shows the name of the server and its delivery type, `Live` or
`Sandbox`. Postmark refuses an Account API token on this call with ErrorCode
10, so the card refuses it too.

## What the server API token permits

The token acts as its server. It sends email through each message stream of
the server, reads the messages and the bounces of the server, and changes its
templates, its message streams, and its settings. Druks cannot narrow the token
for an app, a step, or a request, because Postmark gives no token with less. So
`postmark` gives no names for `access`. Give Druks a server of its own, so that
the token reaches only the email of Druks.

A step of an App file that lists `postmark.api_key` in `secrets` holds the
whole reach of the token. The secrets proxy puts in the token only on requests
to `api.postmarkapp.com`, so the token never enters the box. The step sends the
token in the `X-Postmark-Server-Token` header.

## Postmark in a Python app

`Postmark.get_client()`, from `druks.services.postmark`, gives the client of
the token. It makes these calls of the
[Postmark API](https://postmarkapp.com/developer/api/overview). Each call sends
Postmark's JSON as it is, and returns Postmark's answer:

- `send_email(body, *, message_stream)`:
  [Send a single email](https://postmarkapp.com/developer/api/email-api#send-a-single-email).
  `body` holds `From`, `To`, `Subject`, `HtmlBody` or `TextBody`, and the
  other fields of Postmark, such as `Attachments` and `Metadata`.
- `send_email_with_template(body, *, message_stream)`:
  [Send email with template](https://postmarkapp.com/developer/api/templates-api#email-with-template).
  `body` names a template of the server in `TemplateId` or `TemplateAlias`,
  and gives its variables in `TemplateModel`.
- `get_outbound_message(message_id)`:
  [Outbound message details](https://postmarkapp.com/developer/api/messages-api#outbound-message-details),
  with the status and the events of the email. Postmark keeps an email for the
  retention period of the server, 45 days by default.

A send returns Postmark's answer, which holds the `MessageID` of the email.
Keep it to read the email later with `get_outbound_message`.

Each send names its
[message stream](https://postmarkapp.com/developer/api/message-streams-api),
such as `outbound`, the default transactional stream of a server. The client
sends it as `MessageStream`. Postmark refuses a stream that the server does not
have with ErrorCode 1235.

An email takes at most 50 recipients in `To`, `Cc`, and `Bcc` together. An
attachment holds its content in base64. Postmark takes at most 10 MB for an
email, its attachments included, after the encoding. See
[Attachment and email size limits](https://postmarkapp.com/support/article/1056-what-are-the-attachment-and-email-size-limits).

Postmark takes no
[idempotency key](https://postmarkapp.com/support/article/what-is-an-idempotency-key),
so a send that runs again sends the email again. A send that gets no answer,
such as after a timeout, does not prove that Postmark did not send the email.
So send each email in a step of its own with no `retries`. When that step fails
with no answer, look for the email in the activity of the server before you
send it again.

When Postmark refuses a request, the client raises `PostmarkError`, from
`druks.services.postmark`. Its message names the request, and Postmark's
status, ErrorCode, and message. Its `status_code` and `error_code` hold the
status and the ErrorCode, such as 422 and 406 for an inactive recipient. See
[API error codes](https://postmarkapp.com/developer/api/overview#error-codes).
The client sends each request once, so a 429 of the rate limit raises
`PostmarkError` too.
