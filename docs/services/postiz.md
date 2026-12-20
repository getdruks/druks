---
title: "Postiz"
description: "Connect the public API key of a Postiz organization, and schedule posts on its channels."
---

Druks has one Postiz service: `postiz`. It acts with the public API key of one
Postiz organization. It is in an installation when an enabled app uses it or
`[services.postiz]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect an organization

1. Sign in to Postiz as an admin of the organization that your apps post for.
2. Open **Settings → Developers → Public API**, click the reveal icon, and
   copy the API key. Postiz shows the key only to the admins of the
   organization. See
   [Public API](https://docs.postiz.com/public-api).
3. Paste the key as the API key on the Postiz card in **Settings →
   Connections → Services**, with the API URL of the Postiz.

The API URL is `https://api.postiz.com` for Postiz Cloud. For a Postiz that you
run, it is its `NEXT_PUBLIC_BACKEND_URL`, such as
`https://postiz.example.com/api` for a Postiz that runs from its Docker image.
The card takes only an `https://` address. Each call of Druks goes to
`<API URL>/public/v1/`. Druks checks the key with `GET /public/v1/me`, and the
card shows the name of the organization. Postiz refuses a key that it does not
know with HTTP 401 and `Invalid API key`. A Postiz that you run must be v2.25.0
or later. An older Postiz does not have `GET /public/v1/me`, so the card
refuses its key with HTTP 404.

A channel, such as a LinkedIn page or an X account, is connected in Postiz, not
in Druks. A Postiz that you run connects each network through an OAuth app
that its own environment names, such as `LINKEDIN_CLIENT_ID`. See
[Providers](https://docs.postiz.com/providers).

## Read the figures of a post after 48 hours and seven days

Druks ships the watcher `postiz-post-results`. A new `druks.toml` from
`druks setup` enables Postiz for it. Setup does not change the `druks.toml` of
an existing installation. There, add this table if no app loads Postiz, then
restart Druks.

```toml
[services.postiz]
enabled = true
```

An admin can select the event before anyone connects the Postiz card. To start
runs, [connect an organization](#connect-an-organization).

1. As an admin, open **Workflows → New workflow**. Give the workflow a name
   in **Setup**.
2. In **Start → How it starts**, select **When something happens in a service**.
3. Select **Postiz**, then **The figures of a published Postiz post are due**.
4. Add a step. For example, ask an agent to compare the figures with the
   earlier result of the same post.
5. Save the workflow and restart Druks.

For each field of `postiz.result_due` that a step reads, the editor adds an
optional input.

| Field | Value |
| --- | --- |
| `live_post` | The post on its network, as `<network>:<post ID>`, such as `x:1879000000000000001` |
| `hours` | The age of the post in hours: `48` or `168` |
| `observed_at` | The time when Druks read the figures |
| `views` | The newest total of `Views` or `Impressions`, or null |
| `likes` | The newest total of `Likes` or `Reactions`, or null |
| `comments` | The newest total of `Comments` or `Replies`, or null |
| `shares` | The newest total of `Shares` or `Retweets`, or null |

The network is the part of the `providerIdentifier` of the channel before the
first `-`, such as `linkedin` for a LinkedIn page. The post ID is the
`releaseId` of the post. For `facebook`, it is the part after the last `_`.

Druks polls Postiz once an hour with the key of the card, while a workflow, an
app or a Python subscriber takes the event. Each poll is one run on the card, as
the default account. With no saved position, the first poll records the current
time and publishes nothing. A post that is older than an age at that time gives
no result for that age. It gives a result for each later age.

Each later poll lists the posts of the organization. A post counts when its
state is `PUBLISHED` and its `releaseId` is not empty and not `missing`. A post
that repeats does not count, because Postiz keeps only the `releaseId` of the
last time that it published the post. The age of a post counts from its
`publishDate`. When a post reaches 48 hours, and again when it reaches 168
hours, the poll reads its figures and publishes `postiz.result_due` once. Druks
asks Postiz for the figures only of a post that is due.

Postiz has only the figures of now. When Druks was stopped and a post reached
both ages before the next poll, that poll publishes one result, for 168 hours.
No poll publishes the result for 48 hours after that.

Each network gives its figures under labels of its own. When Postiz has none of
the labels of a figure, the figure is null, never 0. Postiz answers an empty
list when it could not read the network, and then all four figures are null. A
total of 0 that the network gives stays 0.

Each poll sends Postiz one request for the list of posts, and one request for
the figures of each due post. The watcher and your apps use the key of the same
organization, so they share each hourly limit that Postiz sets for it. See
[Rate Limits](https://docs.postiz.com/public-api/introduction#rate-limits). So
a poll reads the figures of at most 10 posts, the posts that became due first.
The other due posts wait for the next poll, in the same order. A post that
reaches its next age while it waits gives one result, for the newest age.

To read the figures at other ages, replace the watcher with a local Watcher
file with the same `name`, and give the ages in hours in `with`. See
[A Watcher file](/manifest-files#a-watcher-file). This file reads them after
one day, three days and 30 days:

```yaml
apiVersion: druks/v1
kind: Watcher
name: postiz-post-results
watches: postiz
runs:
  onSchedule: "0 * * * *"
emits:
  name: postiz.result_due
  label: The figures of a published Postiz post are due
  fields:
    - live_post
    - {name: hours, type: number}
    - {name: observed_at, type: time}
    - {name: views, type: number}
    - {name: likes, type: number}
    - {name: comments, type: number}
    - {name: shares, type: number}
call: postiz.list_due_results
with:
  hours: [24, 72, 720]
```

The [post analytics](https://docs.postiz.com/public-api/analytics/post)
reference of Postiz describes the figures. For the retries of a poll, its time
limit, and what a failed poll keeps, see
[A watcher that calls a client](/manifest-files#a-watcher-that-calls-a-client).

## Publish a post from a step

A step of a workflow calls `create_post` of the client, with the key of the
card. It needs no box and no secret:

```yaml
apiVersion: druks/v1
kind: Workflow
name: publish-a-post
runs:
  onDemand: true
inputs:
  - {name: channel, type: text}
  - {name: text, type: text}
  - {name: date, type: text}
outputs:
  - {name: posts}
steps:
  - name: publish
    call: postiz.create_post
    with:
      post:
        type: schedule
        date: "{{ workflow.date }}"
        shortLink: false
        tags: []
        posts:
          - integration: {id: "{{ workflow.channel }}"}
            value: [{content: "{{ workflow.text }}", image: []}]
            settings: {__type: linkedin}
    outputs:
      - name: posts
        many: true
        fields:
          - {name: post_id, type: text}
          - {name: integration, type: text}
```

`post` is Postiz's body of `POST /posts`. `channel` is the `id` of a channel, as
`list_integrations()` gives it, and `date` is an ISO 8601 time, such as
`2027-01-04T09:00:00Z`. The step gets `posts`: each post that Postiz created,
with its `postId` as `post_id` and the `id` of its channel as `integration`.

When Postiz refuses the post, the run fails with the reason of Postiz. When
Druks gets no answer of Postiz that it can read, Postiz may have created the
post, so look in Postiz before you retry the run. See
[A step that calls a client](/manifest-files#a-step-that-calls-a-client).

## What the API key permits

The key acts as the whole organization: it reads and connects its channels,
uploads media, creates, reads and deletes its posts on each channel, and reads
the figures of its posts. Postiz
has no scopes, so `postiz` gives no names for `access`. When an admin rotates
the key in Postiz, the old key stops working. Then paste the new key on the
card.

A step of an App file that lists `postiz.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to the
host of the API URL, so the key never enters the box. The box also holds the
API URL in `POSTIZ_API_URL`. The step sends the key in the `Authorization`
header as it is, with no `Bearer`: `-H "Authorization: $POSTIZ_API_KEY"`.

## Postiz in a Python app

`Postiz.get_client()`, from `druks.services.postiz`, gives the client of the
key. It makes these calls of the
[Postiz public API](https://docs.postiz.com/public-api), and returns Postiz's
own JSON.

- `get_me()`: the `id` and the `name` of the organization
- `list_integrations()`: the channels of the organization. A post names a
  channel by its `id`
- `create_connect_link(integration, redirect_url="")`: the address of a page of
  Postiz where a person connects a channel of the network `integration`, such
  as `linkedin` or `x`. The page works for one hour. Postiz sends the person to
  `redirect_url` after. Postiz has this call from v2.26.0
- `upload(name, content)`: stores a picture or a video in the media of the
  organization. A post names the `id` and the `path` of the answer in `image`
- `create_post(post)`: creates the posts of `post`, Postiz's body of
  `POST /posts`. It returns `posts`: each post of Postiz's answer, with its
  `postId` as `post_id` and its `integration`. It is the step call of the
  client: see
  [Publish a post from a step](#publish-a-post-from-a-step)
- `list_posts(start_date, end_date)`: the posts between two ISO 8601 times
- `delete_post(post_id)`: deletes the post with each post of its group
- `get_post_analytics(post_id)`: the figures of the post with the Postiz `id`
  `post_id`, over the last seven days. Each figure has a `label` and a total
  for each day. For a post with the `releaseId` `missing`, Postiz answers
  `{"missing": true}` in place of the list

`list_due_results(position, *, hours=(48, 168))` is the call of the
[watcher](#read-the-figures-of-a-post-after-48-hours-and-seven-days). It
returns the next position and the results that are due, each with the fields
of `postiz.result_due`. `hours` holds the ages in hours. Without a position, it
returns the position of now and no result.

Postiz limits `POST /posts` to `API_LIMIT` calls an hour for each
organization: 100 on Postiz Cloud, and 90 on a Postiz that you run unless it
sets `API_LIMIT`. One call can create a post on many channels. A call that runs
again creates its posts again, so call `create_post` in a step of its own.

When Postiz refuses a request, the client raises `PostizError`, from
`druks.services.postiz`. Its message names the request, Postiz's status, and
Postiz's error message, such as each field of the body that Postiz refused. For
a post that Postiz refused, the message names the channel of the post first.
The client sends each request once, so a 429 raises `PostizError` too.
