---
title: "Umami"
---

## Connect an Umami instance

Use a self-hosted Umami instance, version 3.4 or later. Open **Settings → Connections → Umami**.

- Enter a public HTTPS URL, such as `https://umami.example.com`. Druks calls the API there and visitors’ browsers load the tracking script from it.
- Enter an API key for a user who can list the required websites.

Druks checks `GET /api/websites`. If the connection fails, check whether the card reports an invalid key or an unreachable instance.

[Umami — Count daily views](/recipes/umami-count-daily-views)
