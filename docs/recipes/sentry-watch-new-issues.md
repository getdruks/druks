---
title: "Sentry · Watch new issues"
---

Use `sentry-new-issues` to detect the first occurrence of an issue. Further events and regressions of a resolved issue do not count.

For private issue details, [restrict the workflow to a team](/build/choose). The standalone example shares run details with all accounts.

1. [Connect Sentry](/services/sentry) with **Read** on **Organization** and **Issue & Event**.
2. In the [workflow editor](/build/editor), choose **Sentry → A new issue appears**. Add a step, such as creating a ticket from the issue title and URL.
3. [Save and load the workflow](/operate/install-files). [Check the first poll](/fix/triggers#check-the-first-poll). Create a test issue.

The editor adds an optional input for each field of `sentry.issue_created` that a step reads.

| Field | Value |
| --- | --- |
| `issue_id` | Sentry issue ID |
| `short_id` | Short ID of the issue, such as `WEB-1A` |
| `title` | Title of the issue |
| `culprit` | Where the issue happens, such as a function or a route, or null |
| `level` | Level of the issue, such as `error` or `warning` |
| `project` | Slug of the project of the issue |
| `url` | Link to the issue in Sentry |
| `first_seen` | Time of the first event of the issue, as Sentry gives it |

The watcher checks every project available to the token. To restrict a workflow to errors in one project, use the **YAML** tab.

```yaml
runs:
  onEvent:
    sentry.issue_created:
      when: "{{ event.level == 'error' and event.project == 'web' }}"
```

## When the watcher delivers issues

Druks polls every five minutes as the default account. The first poll records the current time. Each later poll publishes up to 50 new issues, oldest first. To allow for indexing delays, Druks checks up to one hour before the latest published issue, starting no earlier than the first poll. Later arrivals outside that window are missed.

Each poll reads all matching pages before it publishes anything. A large backlog can repeatedly exceed the [60-second timeout](/build/yaml/poll). To skip the backlog, replace the watcher with a [Watcher file](/build/yaml/watcher) that uses a new name. **This resets the position and misses earlier issues.**
