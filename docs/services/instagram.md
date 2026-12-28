---
title: "Instagram"
---

Connect Instagram professional accounts to receive comments and messages. Workflows can reply to comments, publish posts and read post metrics. All runs use the installation’s grant.

## Connect the Instagram accounts

1. Link each Instagram professional account to a Facebook Page. See Meta's
   [Instagram API with Facebook Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login).
   An account with no Page cannot connect.
2. In your Meta app, set the Facebook Login redirect URL to `https://<dashboard-host>/api/oauth/callback`.
3. In **Settings → Connections → Instagram**, enter the Meta **App ID** as client ID and **App secret** as client secret. Choose a **Verify token** for webhooks.
4. Select **Continue to Instagram** and sign in to Facebook with an account that manages the Pages. In Meta, select the Pages and linked Instagram accounts and approve access.

## Requested permissions

- `instagram_basic` reads the account.
- `instagram_manage_comments` receives and reads the comments, and answers
  them in public and in private.
- `instagram_manage_messages` receives the messages.
- `instagram_content_publish` publishes posts.
- `instagram_manage_insights` reads account and post insights.
- `pages_show_list` lists the Pages you manage.
- `business_management` includes Pages owned by a business portfolio.
- `pages_read_engagement` reads the content of each Page. Meta needs it for the
  comments and for the answers.
- `pages_manage_metadata` subscribes the Meta app to each Page.

## Access

Druks selects [Pages](https://developers.facebook.com/docs/graph-api/reference/user/accounts/) with a linked Instagram account where the installer has the `MANAGE` task. Insights access alone is insufficient.
Installation fails if no Page qualifies or a [subscription](https://developers.facebook.com/documentation/instagram-platform/webhooks/setup) fails.

Druks stores a [Page token](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived) for each Page and its linked Instagram account. It discards the installer’s user token.

Check the account names on the card. If you see only IDs, install again to refresh names. This replaces the list.
**Disconnect** removes access in Druks. Revoke access in Meta separately.

[Publish a post](/recipes/meta-publish) · [Post metrics](/events/meta-results) · [Instagram events](/events/instagram) · [Meta — Reply on Instagram](/recipes/meta-reply-on-instagram) · [Instagram client](/clients/instagram)
