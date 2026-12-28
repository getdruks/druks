---
title: "Choose a ticket tracker"
---

In **Software Factory → Settings**, select the tracker and save. Linear is the default.

| Tracker | What starts a build |
| --- | --- |
| **druks** | Move a board ticket to **Ready for Agent**. |
| [Linear](/services/linear) or [Jira](/services/jira) | Move the ticket to the configured trigger status. |
| [GitHub](/services/github) | Apply the trigger label on an issue. |
| **none** | No ticket tracker. |

Save the tracker before choosing statuses. For Linear, Jira and GitHub, set the status or label for trigger, in progress, in review, done and resting. Keep resting distinct from trigger to prevent a new build.

An empty in-review or resting value leaves the status unchanged. Canceling a build or closing its pull request without merging returns an in-progress or in-review ticket to the resting status if you configured one.

## Choose a repository

Use a project or label that names a repository in Software Factory. You can omit the owner. If no repository matches, Druks comments on the ticket. A ticket keeps the repository from its first build.

The [agent’s start tool](/use/ticket-tools) takes `owner/name` and skips the trigger status. Work moves to in progress when the build runs. A scheduled, running or waiting build prevents a duplicate.

## GitHub Issues

Subscribe the operator App to **issues**. Enter label names for each status, such as `ready-for-agent` and `agent:in-progress`. Druks creates missing labels when it applies them, removes the other status labels and closes issues marked done.

Use the issue’s own repository. An unrelated App’s label cannot trigger a build. Identify issues as `owner/repo#number`. Encode `#` as `%23` in a URL path.

[Build dependencies](/use/dependencies) · [Who starts the run](/use/assignment)
