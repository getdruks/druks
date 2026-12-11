---
title: "Microsoft"
description: "Connect a Microsoft Entra app registration to Outlook Mail, and see what each sign-in permits."
---

Druks has one Microsoft service that people sign in to: `outlook_mail`. It is in
an installation when an enabled app uses it or `[services.outlook_mail]` in
`druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

A step of an App file names what a sign-in must grant. See
[The access of a step](/manifest-files#the-access-of-a-step).

## Connect a Microsoft Entra app registration

Register an app for the card in the Microsoft Entra admin center:

1. Under **App registrations**, add a registration for **Accounts in this
   organizational directory only**, one tenant.
2. Add the platform **Web** with the redirect URI
   `https://<dashboard-host>/api/oauth/callback`.
3. Under **Certificates & secrets**, add a client secret. Entra shows its value
   once. The secret expires on the date that you choose. Before that date, add
   a new secret and paste it on the card.
4. Under **API permissions**, add the delegated Microsoft Graph permissions
   `User.Read`, `offline_access`, `Mail.Read`, `Mail.ReadWrite`, and
   `Mail.Send`. When your tenant does not let people consent to an app, an
   admin grants the consent for the tenant on the same page.
5. Paste the **Directory (tenant) ID**, the **Application (client) ID**, and the
   secret on the card in **Settings → Connections → Services**.

The card takes the ID of one tenant. It refuses `common`, `organizations`,
`consumers`, and a domain name, because one installation serves one
organization. So a personal Microsoft account and an account of another tenant
cannot sign in. Druks reads the signed-in user from Graph's `/me`. The mailbox
address and the name label the sign-in, and the object id of the user names it.
So a new sign-in of the same user updates that sign-in, also after a revoke.

Entra gives a new refresh token at each refresh, and Druks keeps it. When Entra
refuses a refresh with `invalid_grant` or `interaction_required`, Druks revokes
the sign-in. The person then signs in again in Settings.

## What each sign-in permits

| Service | Host | Name in `access` | Graph permission | What it permits |
| --- | --- | --- | --- | --- |
| `outlook_mail` | `graph.microsoft.com` | `outlook_mail.read` | `Mail.Read` | Read the mail of the mailbox |
| `outlook_mail` | `graph.microsoft.com` | `outlook_mail.write` | `Mail.ReadWrite` | Read, make, change, and delete mail and drafts. Not send |
| `outlook_mail` | `graph.microsoft.com` | `outlook_mail.send` | `Mail.Send` | Send mail as the person |

Entra gives no token with fewer permissions than the sign-in holds. Each token
of a sign-in holds each Mail permission that the person consented to, whatever
a step names. The names choose what the consent asks for and which sign-ins a
step accepts. So a step that names `outlook_mail.read` gets a token that sends
mail when the sign-in consented to `Mail.Send`. An app registration that serves
two Microsoft cards puts the permissions of both into each token, so use one
app registration for each card.

## Outlook Mail in a Python app

`OutlookMail.get_client(connection)`, from `druks.services.outlook_mail`, gives
the client of a sign-in. It makes these calls of the
[Graph mail API](https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview).
Each call sends Graph's JSON as it is, and returns Graph's answer:

- `list_messages(folder, params)`, where `folder` is the id of a folder or a
  name that Graph knows, such as `inbox`, and `params` holds Graph's query
  parameters, such as `{"$top": 25}`
- `get_next_page(next_link)`, which reads the page that the `@odata.nextLink`
  of a page names. It refuses a link that leads elsewhere than
  `https://graph.microsoft.com`, and sends no request with it.
- `get_message(message_id)`
- `create_reply(message_id, body)`, which makes a draft that answers the
  sender. It sends nothing.
- `send_draft(draft_id)`, the only call that sends mail

[Send](https://learn.microsoft.com/en-us/graph/api/message-send) takes no
idempotency key, and a step that runs again after an interruption sends the
request again. So make the draft in one step, and send it in a step of its own
with no `retries`. When a send gets no answer, the mail can have gone out:
check Sent Items before you send again.

When Graph refuses a request, the client raises `MicrosoftError`, from
`druks.services.microsoft`. Its message names the request, and Graph's status,
error code, and message.
