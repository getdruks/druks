---
title: "TikTok"
---

## What TikTok must approve

- [TikTok Accounts](https://business-api.tiktok.com/portal/docs/accounts-api-authorization/v1.3) requires `user.info.basic`, `comment.list`, `comment.list.manage`, `message.list.read` and `message.list.send`. Installation requests all five scopes.
- Private replies and high-intent events need [Business Messaging](https://business-api.tiktok.com/portal/docs/access-to-business-messaging-api/v1.3). TikTok requires a data security review and excludes accounts in the European Economic Area, Switzerland and the UK.
- High-intent events also require [Comment-to-Message](https://business-api.tiktok.com/portal/docs/enable-or-disable-comment-to-message-for-a-business-account/v1.3). TikTok controls which accounts can enable it.

## Connect the account

1. Open your app in [My Apps](https://ads.tiktok.com/marketing_api/apps/). Set the account holder redirect URL to `https://<dashboard-host>/api/oauth/callback/`. Keep the final slash.
2. In **Settings → Connections → TikTok**, enter the **App ID** as client ID and **Secret** as client secret. Save.
3. Select **Continue to TikTok**. Sign in to the TikTok account and authorize access.

Druks stores the account’s business ID (`open_id`). Installing as another account replaces it.
Druks [renews access](https://business-api.tiktok.com/portal/docs/accounts-api-authentication/v1.3) automatically. Select **Change access at TikTok** before the refresh token expires.
**Disconnect** removes access in Druks. Revoke access in TikTok separately.

## Access

The installed account can read the profile, manage comments and exchange direct messages. A YAML [`call` step](/build/yaml/call#credentials) uses the grant on the server. The sandbox never receives the token.

[TikTok events](/events/tiktok) · [TikTok — Reply to a comment](/recipes/tiktok-reply-to-a-comment) · [TikTok client](/clients/tiktok)
