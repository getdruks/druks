---
title: "Slack"
---

## Connect Slack

In **Settings → Connections**, select **Connect** for Slack. If Druks offers **Continue to Slack**, authorize the workspace. If it’s already connected, [link your Slack account](/use/slack).

## Create your own Slack app

1. Set [`urls.endpoint` and the public webhook host](/operate/network).
2. In **Settings → Connections**, select **Connect** for Slack, then **Create it at Slack**.
3. Choose the workspace. Review the settings and create the app.
4. Copy the signing secret, client ID and client secret from **Basic Information** into Druks. Select **Save**.
5. Select **Continue to Slack** and authorize the workspace.
6. In Slack’s **Event Subscriptions**, verify the Request URL again. The first check ran before Druks had the signing secret.

## Check the Slack app

| Field | URL |
| --- | --- |
| Events | `https://<webhook-host>/_external/slack/events/` |
| Interactivity | `https://<webhook-host>/_external/slack/interactivity/` |
| Redirect | `https://<dashboard-host>/api/oauth/callback` |

The bot receives direct messages, messages in channels it joins and notifications when someone joins those channels.
Druks checks signatures and rejects events older than five minutes.
The manifest leaves token rotation off. Tokens remain valid until revoked.

Bot scopes include `chat:write`, `chat:write.customize`, `channels:history`, `channels:read`, `groups:history`, `groups:read`, `im:history`, `mpim:history`, `users:read`, `files:read`, `files:write` and `reactions:write`.

## Update permissions

1. Under **OAuth & Permissions**, add each bot scope that it lacks.
2. Under **Event Subscriptions**, subscribe the bot to each event that it lacks.
3. Under **Interactivity & Shortcuts**, set **Interactivity** to on. Then set the
   Request URL to the Interactivity URL.
4. Select **Change access at Slack**. Approve the new scopes for the workspace.

Without `chat:write.customize`, replies show the Slack app’s name. Without `files:write`, Druks sends images as links.

[Link your account](/use/slack) · [Channel agents](/operate/slack)
