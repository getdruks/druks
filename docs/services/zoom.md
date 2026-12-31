---
title: "Zoom"
---

## Connect Zoom

1. In the Zoom App Marketplace, build a General app that the user manages.
2. Set the redirect URL: `https://<dashboard-host>/api/oauth/callback`.
3. Add `user:read:user` to identify the user. Add any scopes your app needs, such as
   `cloud_recording:read:list_user_recordings`.
4. Paste the client ID and the client secret on the card in **Settings → Connections**.
5. Each user opens the Zoom card and connects their account.

**A step with `access: [zoom]` gets every scope on the Zoom app.** Give the app only the scopes you need.

## Receive recording events

1. Paste the secret token of the app in **Webhook secret token** on the card.
   Do this first, because Zoom checks the endpoint when you add it, and Druks
   answers the check with that token.
2. Set the event notification endpoint URL:

   `https://<webhook-host>/_external/zoom/events/`

3. Select the event **All Recordings have completed**.

Druks checks the signature of each delivery with the secret token, and refuses
a delivery that Zoom signed more than five minutes before. A completed recording publishes `zoom.recording_completed`.

Zoom keeps the file of a recording on another host than `api.zoom.us`. A
sandbox sends the sign-in only to `api.zoom.us`, so a step lists the recordings
and cannot download a file.

[Zoom event fields](/events/zoom)
