---
title: "Read post metrics after 48 hours and seven days"
sidebarTitle: "Meta post metrics"
---

Subscribe to the event for your service. No webhook setup is needed for these events.

| Event | Match a post by `live_post` | Permissions |
| --- | --- | --- |
| `facebook_pages.result_due` | `facebook:<post ID>` without the Page ID | `read_insights`, `pages_read_engagement`, `pages_manage_engagement` |
| `instagram.result_due` | `instagram:<media ID>` | `instagram_manage_insights`, `instagram_basic`, `pages_read_engagement` |

The [watcher](/use/watchers) checks hourly while an app, workflow or Python subscriber uses the event. The first poll sets a starting point. Each poll reads up to ten posts across the service’s accounts, oldest due first. A post that passes both ages between polls produces one result for the later age.

Match `live_post` to the [publishing step’s result](/recipes/meta-publish). Use `hours` (48 or 168) to distinguish the two readings. `observed_at` records the actual read time. Missing values for `views`, `likes`, `comments` or `shares` are null.
