---
title: "Umami"
description: "Connect an Umami instance, and count the daily page views of each tagged link."
---

Druks has one Umami service: `umami`. It acts with the API key of one user of
your Umami instance. It is in an installation when an enabled app uses it or
`[services.umami]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an Umami instance

On the Umami card in **Settings → Connections → Services**, paste:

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
of each website on each ended day, the watcher publishes `umami.day_counted`.

The watcher reads each website of the user of the API key. It needs no
argument.

A new `druks.toml` from `druks setup` enables Umami. On an existing
installation, add this table if no app loads Umami, then restart Druks.

```toml
[services.umami]
enabled = true
```

Druks runs the watcher only when a workflow, an app or a Python subscriber
takes `umami.day_counted`. Each poll is one run on the card, as the default
account.

| Field | Value |
| --- | --- |
| `website_id` | ID of the website in Umami |
| `domain` | Domain of the website in Umami, such as `ada.cafe` |
| `placement_id` | Value of `utm_content`, such as `spring-banner` |
| `day` | Day of the count in `time_zone`, such as `2027-01-04` |
| `pageviews` | Page views with the tag on that day, a number |
| `time_zone` | Time zone of the day, such as `Europe/Lisbon` |
| `observed_at` | Time when the watcher read the count |

`pageviews` counts page views, not people. A person who opens a tagged link
twice counts twice. Umami gives the count with
[Get website UTM metrics](https://docs.umami.is/docs/api-reference/get-website-utm-metrics),
one request for each website of each day. A website with no tagged page view
on a day publishes nothing for that day.

A workflow that wants the counts of one website filters on `domain` or on
`website_id` in `onEvent`. `website_id` is the ID that Umami shows in the
settings of the website, and in its tracking code as `data-website-id`. See
[A start by an event](/manifest-files#a-start-by-an-event).

```yaml
runs:
  onEvent:
    umami.day_counted:
      domain: ada.cafe
```

### Set the time zone, or read one website

The watcher takes two arguments in `with`:

- `time_zone`: the time zone of the days, as an IANA name such as
  `Europe/Lisbon`. A day goes from midnight to midnight in this time zone, so
  a day on which the clocks change has 23 or 25 hours. The watcher of Umami
  gives `UTC`.
- `website`: the ID of the only website that the watcher reads. Without it,
  the watcher reads each website. A website that the key does not reach gives
  no count.

To change them, put this Watcher file in `<DRUKS_DATA_DIR>/manifests/` and
restart Druks. It has the name of the watcher of Umami, so it replaces that
watcher and goes on from the saved position.

```yaml
apiVersion: druks/v1
kind: Watcher
name: umami-daily-visits
watches: umami
runs:
  onSchedule: "30 * * * *"
emits:
  name: umami.day_counted
  label: Umami counts the page views of a day
  fields:
    - website_id
    - domain
    - placement_id
    - day
    - {name: pageviews, type: number}
    - time_zone
    - {name: observed_at, type: time}
call: umami.list_daily_visits
with:
  time_zone: Europe/Lisbon
  website: 4f2c0a3e-8b1d-4e6f-9a7c-2d5b8e1f3a60
```

### When the watcher delivers counts

With no saved position, the first poll records the day before today in
`time_zone` and publishes nothing. So the first day that the watcher counts is
the day of the first poll, once it ends. No earlier day arrives. A day that has
not ended in `time_zone` waits for a later poll, and a poll with no ended day
to read sends Umami no request.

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
