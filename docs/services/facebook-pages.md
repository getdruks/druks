---
title: "Facebook Pages"
---

Connect Facebook Pages to receive comments and Messenger messages. Workflows can reply to comments, publish posts and read post metrics. All runs use the installation’s grant. Instagram is optional.

## Connect the Pages

1. In your Meta app, set the Facebook Login redirect URL to `https://<dashboard-host>/api/oauth/callback`.
2. In **Settings → Connections → Facebook Pages**, enter the Meta **App ID** as client ID and **App secret** as client secret. Choose a **Verify token** for webhooks.
3. Select **Continue to Facebook Pages** and sign in to Facebook with an account that manages the Pages. In Meta, select the Pages and approve access.

## Requested permissions

- `pages_show_list` lists the Pages you manage.
- `business_management` includes Pages owned by a business portfolio.
- `pages_manage_posts` publishes posts.
- `read_insights` reads Page and post insights.
- `pages_manage_metadata` subscribes the Meta app to each Page.
- `pages_read_engagement` reads the content of each Page.
- `pages_read_user_content` reads the comments of other people on the posts of
  each Page.
- `pages_manage_engagement` answers the comments in public.
- `pages_messaging` receives the messages in Messenger, and answers a comment
  in a private message.

## Access

Druks keeps a Page token for each [selected Page](https://developers.facebook.com/docs/graph-api/reference/user/accounts/) where the installer has the `MANAGE` task. It discards the installer’s user token.
Druks [subscribes](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/webhooks-for-pages/) to `feed`, `messages` and `message_echoes` on each Page.
Installation fails if no Page qualifies or a subscription fails.

Check the Page names on the card. The installer needs the `CREATE_CONTENT` task to publish. If you see only IDs, install again to refresh names. This replaces the list.
**Disconnect** removes access in Druks. Revoke access in Meta separately.

[Publish a post](/recipes/meta-publish) · [Post metrics](/events/meta-results) · [Facebook Pages events](/events/facebook-pages) · [Meta — Reply on Facebook](/recipes/meta-reply-on-facebook) · [Facebook Pages client](/clients/facebook-pages)
