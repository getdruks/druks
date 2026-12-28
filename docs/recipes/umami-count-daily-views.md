---
title: "Umami · Count daily views"
---

[Connect Umami](/services/umami) and start a workflow on `umami.daily_views_ready`. The built-in `umami-daily-visits` watcher counts views from each `utm_content` tag per website and completed day. For example, `https://ada.cafe/?utm_content=spring-banner` uses the tag `spring-banner`. Two visits by the same person count twice.

| Field | Value |
| --- | --- |
| `website_id` | ID of the website in Umami |
| `domain` | Domain of the website in Umami, such as `ada.cafe` |
| `utm_content` | Tag of the link, such as `spring-banner` |
| `day` | Day of the count, such as `2027-01-04` |
| `pageviews` | Page views with the tag on that day, a number |
| `observed_at` | Time when the watcher read the count |

The watcher checks every site the API key can reach. To [filter one workflow](/build/yaml/events), use the domain or `website_id`. Find the ID in Umami’s website settings or the tracking code’s `data-website-id`.

```yaml
runs:
  onEvent:
    umami.daily_views_ready:
      when: "{{ event.domain == 'ada.cafe' }}"
```

## Restrict the watcher to one website

Install this [Watcher file](/build/yaml/watcher) with your ID in `website`. It replaces the watcher for all workflows and reuses the saved position.

```yaml
apiVersion: druks/v1
kind: Watcher
name: umami-daily-visits
watches: umami
runs:
  onSchedule: "30 * * * *"
emits:
  name: umami.daily_views_ready
  label: The daily views of a link are ready in Umami
  fields:
    - website_id
    - domain
    - utm_content
    - day
    - {name: pageviews, type: number}
    - {name: observed_at, type: time}
call: umami.list_daily_visits
with:
  website: 4f2c0a3e-8b1d-4e6f-9a7c-2d5b8e1f3a60
```

## When the watcher delivers counts

Druks checks hourly as the default account. Days follow the [installation timezone](/operate/toml). The [first poll](/fix/triggers#check-the-first-poll) saves yesterday’s date and publishes nothing. Expect the first counts after the next midnight. A day without tagged views produces no event.

Druks reads completed days in order, then websites by ID. Each poll makes up to 100 [metrics requests](https://docs.umami.is/docs/api-reference/get-website-utm-metrics), one per site per day. The next poll continues where the last successful poll stopped. Sites without tagged views also advance the position. [Failed polls](/build/yaml/poll#failures) keep the old position.
