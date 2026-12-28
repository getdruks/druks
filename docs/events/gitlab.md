---
title: "GitLab events"
---

You need the Maintainer or Owner role in the GitLab project.

1. Select **Settings → Webhooks → Add new webhook**.
2. In **URL**, enter the webhook address.

   `https://<webhook-host>/_external/gitlab/events/`

3. Select **Generate signing token**, and copy the token. GitLab shows it only
   once.
4. In **Trigger**, select the events that you use: **Push events** for a
   [collection of skills](/operate/skills), and **Work item events**,
   **Merge request events**, and **Pipeline events** for your apps.
5. Select **Add webhook**.
6. Paste the signing token in **Webhook signing token** on the [GitLab card](/services/gitlab).

GitLab signs each delivery with a [signing token](https://docs.gitlab.com/user/project/integrations/webhooks/#signing-tokens). Druks checks `webhook-signature` and rejects signatures older than five minutes. It ignores repeat `webhook-id` values for 24 hours. The `X-Gitlab-Token` secret token cannot sign a delivery.

The card holds one signing token, and GitLab makes a new token for each
webhook. To receive the events of more projects, give each webhook the same
token with the `signing_token` attribute of the
[Project webhooks API](https://docs.gitlab.com/api/project_webhooks/). On the
Premium or Ultimate tier, a
[group webhook](https://docs.gitlab.com/user/project/integrations/webhooks/#group-webhooks)
sends the events of each project of a group.

## Published events

Each event contains `project_id` and `project_path`, such as `acme/web`. Use the ID to track a project across renames and moves.

| Event | Additional fields |
| --- | --- |
| [`gitlab.issue_changed`](https://docs.gitlab.com/user/project/integrations/webhook_events/#work-item-events) | `issue_iid` (project issue number), `action` and `state`, such as `open` and `opened` |
| [`gitlab.merge_request_changed`](https://docs.gitlab.com/user/project/integrations/webhook_events/#merge-request-events) | `merge_request_iid`, `action` and `state`, such as `merge` and `merged` |
| [`gitlab.pipeline_changed`](https://docs.gitlab.com/user/project/integrations/webhook_events/#pipeline-events) | `pipeline_id`, `ref`, `sha`, `status` and `merge_request_iid` (empty outside a merge request) |
| [`gitlab.repo_pushed`](https://docs.gitlab.com/user/project/integrations/webhook_events/#push-events) | `to_default_branch` is true for a push to the default branch. |

Druks acknowledges other events, such as task or comment changes, without publishing them.
