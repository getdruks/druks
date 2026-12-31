---
title: "Settings API"
---

Use `GET` to read settings and `PATCH` to change them. Admins change shared settings at `/api/settings`. Each account changes its preferences at `/api/settings/personal`. The personal route uses the
authenticated account. It returns `timezone`, `theme`, `notificationChannelId`,
`chatSubscription`, and `dockApps`.

Until you pin an app, `GET` returns `null` for `dockApps`. The dock shows the first five available apps in the saved order.
Send the full ordered list of unique app names in a `PATCH`. An empty list clears all pins. Omitting `dockApps` or sending `null` leaves the list unchanged.

Set `chatSubscription` to `anthropic` or `openai` for personal Chat. Use `null` to follow the team’s Chat model. A
`PATCH` without `chatSubscription` leaves it as it is, and `null` clears it. The route
rejects a subscription that you have not connected. See
[your Chat model](/use/preferences). The route
rejects execution settings. The installation API rejects timezone changes.
