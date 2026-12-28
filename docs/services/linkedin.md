---
title: "LinkedIn"
description: "Connect your LinkedIn Page, and receive the comments that people write on its posts."
---

Druks has one LinkedIn service: `linkedin`. It receives the comments that
people write on the posts of your LinkedIn Page. It acts with the grant of an
administrator of the Page, through a developer app of your own. LinkedIn sends
its notifications straight to the webhook of Druks. Druks sends no post,
comment, reply, or message to LinkedIn.

It is in an installation when an enabled app uses it or
`[services.linkedin]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks). When no app uses it, add
this table, then restart Druks.

```toml
[services.linkedin]
enabled = true
```

## What LinkedIn must approve

- The app needs the
  [Community Management API](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/community-management-api-migration-guide)
  at the **Standard tier**. LinkedIn first gives the Development tier, which
  sends no notifications. A super admin of your Page must verify the app
  before you request access.
- The install asks for two permissions of that product.
  `rw_organization_admin` reads the role of the member and creates the
  subscription to the notifications. `r_organization_social_feed` reads each
  comment.
- The member who approves the install must have the approved `ADMINISTRATOR`
  role on the Page. See
  [Organization Access Control by Role](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/organizations/organization-access-control-by-role).

## Connect the Page

Do these steps in this order. LinkedIn checks the webhook with the client
secret of the card, and it subscribes only a webhook that passed the check.

1. In the [LinkedIn Developer Portal](https://www.linkedin.com/developers/apps),
   open your app. In the **Auth** tab, add the redirect URL
   `https://<dashboard-host>/api/oauth/callback`.
2. On the LinkedIn card in **Settings → Connections**, paste:
   - the application ID: the number in the address of the app, such as
     `212345678` in `https://www.linkedin.com/developers/apps/212345678/auth`
   - the organization ID: the number in the address of the admin view of the
     Page, such as `2414183` in `https://www.linkedin.com/company/2414183/admin/`
   - the **Client ID** and the **Primary Client Secret** of the app, from its
     **Auth** tab
3. Save the card.
4. In the **Webhooks** tab of the app, register the address
   `https://<webhook-host>/_external/linkedin/events/`. LinkedIn takes only a
   public HTTPS address, so set `urls.webhook_host`, or `urls.endpoint`, to it
   first. Druks answers the check of LinkedIn with the client secret of the
   card. It refuses a check whose `challengeCode` is not a UUID. See
   [Webhooks](https://learn.microsoft.com/en-us/linkedin/shared/api-guide/webhook-validation).
5. Select **Continue to LinkedIn**. Sign in to LinkedIn as an administrator of
   the Page, and allow the access.

After the approval, Druks reads the member from the approved administrator
roles of the member. Then it subscribes the app, the member, and the Page to
`ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS`, with the webhook address of step 4.
See
[Organization Social Action Notifications](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/organizations/organization-social-action-notifications).
When the member is not an approved administrator of the Page, or LinkedIn
refuses the subscription, the install fails, and Druks keeps no grant.

LinkedIn keeps the subscription while the grant of the member is valid and the
member is an administrator of the Page. An access token of LinkedIn is valid
for 60 days. When LinkedIn also gives a refresh token, Druks refreshes the
access token, and the grant is valid for one year. Select **Change access at
LinkedIn** before the grant ends. See
[Refresh Tokens with OAuth 2.0](https://learn.microsoft.com/en-us/linkedin/shared/authentication/programmatic-refresh-tokens).
**Disconnect** on the card ends the grant in Druks, not in LinkedIn.

## Receive comments

Druks checks the `X-LI-Signature` header of each delivery: the HMAC-SHA256 of
`hmacsha256=` and the body, with the client secret of the card. It refuses a
delivery without a valid signature with HTTP 401.

A delivery holds up to 10 notifications. Druks reads the comment of each
`COMMENT` and `ADMIN_COMMENT` notification of the Page of the card with the
[Comments API](https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/comments-api).
Druks publishes `linkedin.comment_received` for a `COMMENT` from another
member or Page. For both actions, Druks also publishes replies from your Page.
Druks reads the author of the comment that your Page answered. It puts the
reply in the conversation of that author. Druks skips comments that your Page
writes directly on a post or in reply to its own comments. LinkedIn notifies
only the comments on public posts.

| Field | Value |
| --- | --- |
| `conversation_key` | `linkedin:<account>:<person>` |
| `message_id` | The ID of the comment |
| `network` | `linkedin` |
| `account` | The organization ID of the Page |
| `person` | The ID of the other member or Page, such as `f49f2kf0` for `urn:li:person:f49f2kf0` |
| `direction` | `in` when another member or Page comments. `out` when your Page replies. |
| `kind` | `comment` |
| `text` | The text of the comment |
| `sent_at` | The time of the comment or reply |
| `live_post` | `linkedin:` and the URN of the share, such as `linkedin:urn:li:share:123`. Empty when LinkedIn leaves out the share. |
| `comment_id` | The ID of the comment |

A workflow starts on the event with `onEvent`. See
[A start by an event](/manifest-files#a-start-by-an-event).

LinkedIn can send a notification more than once, in another delivery too.
Druks claims each notification for 24 hours, so a notification that LinkedIn
sends again publishes nothing. A comment that its author deleted before Druks
reads it publishes nothing. When Druks cannot read another comment, it answers
the delivery with an error, and LinkedIn sends the delivery again. Druks
releases the claims of a delivery that fails, so the next attempt publishes
each of its comments again. A workflow that starts with `onEvent` starts once,
when the delivery succeeds. A Python subscriber must be idempotent.

## What the grant permits

The grant acts as the administrator who approved the install. With
`rw_organization_admin`, it can also manage the Page. Druks uses it only to
read the role of the member, to create the subscription, and to read comments.
`linkedin` has no host, so no step of an App file holds the grant, and
`linkedin` gives no names for `access`.
