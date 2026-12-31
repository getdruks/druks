---
title: "Postiz · Measure a post"
---

The `postiz-post-results` watcher reads [analytics](https://docs.postiz.com/public-api/analytics/post) at 48 and 168 hours after publication.

Every account can see results in this standalone workflow. For private reports, [use a team app](/build/choose).

1. [Connect a Postiz organization](/services/postiz).
2. In the [workflow editor](/build/editor), select **Postiz → The figures of a published Postiz post are due**. Add a step to compare each result with the previous one.
3. [Save and load the workflow](/operate/install-files). The [first poll](/fix/triggers#check-the-first-poll) records the starting time. Only measurement times that fall after that poll can trigger a run.

The editor adds an optional input for each field of `postiz.result_due` that a step reads.

| Field | Value |
| --- | --- |
| `live_post` | The post on its network, as `<network>:<post ID>`, such as `x:1879000000000000001` |
| `hours` | The age of the post in hours: `48` or `168` |
| `observed_at` | The time when Druks read the figures |
| `views` | The newest total of `Views` or `Impressions`, or null |
| `likes` | The newest total of `Likes` or `Reactions`, or null |
| `comments` | The newest total of `Comments` or `Replies`, or null |
| `shares` | The newest total of `Shares` or `Retweets`, or null |

A missing metric is null. A measured zero stays zero. If the network returns no metrics, all four are null.

## Which posts count?

Druks checks hourly as the default account. It measures non-repeating `PUBLISHED` posts with a `releaseId` other than empty or `missing`. Age starts at `publishDate`.

The network is the part of `providerIdentifier` before the first hyphen. The post ID is `releaseId`. For Facebook, use the part after the last underscore. A temporary TikTok ID produces no result until it contains only digits.

Each poll requests the list of posts and then metrics for up to ten posts, oldest due first. The watcher shares the organization’s [rate limit](https://docs.postiz.com/public-api/introduction#rate-limits) with your apps. The next poll handles the rest. If a post passed both measurement times, Druks reports only the later result. Postiz supplies current totals.

## Change measurement times

To measure after one, three and 30 days, install this [Watcher file](/build/yaml/watcher). The same name preserves the saved position. Set `hours` in hours.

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

[Poll limits and retries](/build/yaml/poll)
