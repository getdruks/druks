---
title: "Umami"
description: "Connect an Umami instance, and count the daily page views of each tagged link."
---

Druks has one Umami service: `umami`. It acts with the API key of one user of
your Umami instance. It is in an installation when an enabled app uses it or
`[services.umami]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an Umami instance

On the Umami card in **Settings → Connections**, paste:

- **URL**: the public `https` address of an Umami 3.4 or later, such as
  `https://umami.example.com`.
- **API key**: a key of a user of that instance. Umami Cloud offers no API
  keys.

Druks checks the key with `GET /api/websites`. When Umami refuses the key, the
card says that Umami did not accept it. When Druks gets no answer, the card
says that Druks could not reach the instance.

## Count the daily page views of each tagged link

Druks ships the watcher `umami-daily-visits`. Once an hour, it reads from Umami
how many page views each tag brought to each website on each day that ended. A
tag is the value of `utm_content` in the address of a link, such as
`spring-banner` in `https://ada.cafe/?utm_content=spring-banner`. For each tag
of each website on each ended day, the watcher publishes
`umami.daily_views_ready`.

The watcher reads each website of the user of the API key. It needs no
argument.

A new `druks.toml` from `druks setup` enables Umami. On an existing
installation, add this table if no app loads Umami, then restart Druks.

```toml
[services.umami]
enabled = true
```

Druks runs the watcher only when a workflow, an app or a Python subscriber
takes `umami.daily_views_ready`. Each poll is one run on the card, as the
default account.

| Field | Value |
| --- | --- |
| `website_id` | ID of the website in Umami |
| `domain` | Domain of the website in Umami, such as `ada.cafe` |
| `utm_content` | Tag of the link, such as `spring-banner` |
| `day` | Day of the count, such as `2027-01-04` |
| `pageviews` | Page views with the tag on that day, a number |
| `observed_at` | Time when the watcher read the count |

`pageviews` counts page views, not people. A person who opens a tagged link
twice counts twice. Umami gives the count with
[Get website UTM metrics](https://docs.umami.is/docs/api-reference/get-website-utm-metrics),
one request for each website of each day. A website with no tagged page view
on a day publishes nothing for that day.

A workflow that wants the counts of one website reads `event.domain` or
`event.website_id` in `when`. `website_id` is the ID that Umami shows in the
settings of the website, and in its tracking code as `data-website-id`. See
[A start by an event](/manifest-files#a-start-by-an-event).

```yaml
runs:
  onEvent:
    umami.daily_views_ready:
      when: "{{ event.domain == 'ada.cafe' }}"
```

### Read one website

The watcher takes the argument `website` in `with`: the ID of the only website
that it reads. Without it, the watcher reads each website. A website that the
key does not reach gives no count.

To set it, put this Watcher file in `<DRUKS_DATA_DIR>/manifests/`. Then restart
Druks, or run `druks apps install` with [the app
server](/deployment#the-app-server). It has the name of the watcher of Umami, so
it replaces that watcher and goes on from the saved position.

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

### When the watcher delivers counts

A day goes from midnight to midnight in the
[installation timezone](/configuration#personal-and-installation-settings).
With no saved position, the first poll records the day before today and
publishes nothing. So the first day that the watcher counts is the day of the
first poll, once it ends. No earlier day arrives. A day that has not ended
waits for a later poll, and a poll with no ended day to read sends Umami no
request.

Each poll reads the ended days after its position, oldest first, and the
websites of a day in the order of their IDs. It moves the position to the last
website that it read. A website with no tagged page view moves the position
too. When Umami refuses a request, or does not answer, the poll fails and
keeps its position. The next poll reads from that position again.

A poll sends at most 100 requests for counts, one for each website of each
day. After a break, or with more than 100 websites, the next polls read the
rest, 100 requests each. For the retries of a poll, its time limit, and what a
failed poll keeps, see
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).
