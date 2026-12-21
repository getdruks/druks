---
title: "GitLab"
description: "Connect a GitLab.com access token and receive project events."
---

Druks has one GitLab service: `gitlab`. It acts with one access token of
GitLab, and receives the events of GitLab webhooks. It is in an installation
when an enabled app uses it or `[services.gitlab]` in `druks.toml` turns it on.
See [Services of Druks](/configuration#services-of-druks).

## Connect an access token

A project access token acts as a bot user that is a member of one project only.
It is the token with the smallest reach. Add it in the project that your apps
use:

1. In the project, select **Settings → Access tokens**, then **Add new token**.
   You need the Maintainer or Owner role in the project.
2. Give the token a name, such as `Druks`, and an expiration date.
3. Select the role **Reporter**.
4. Select the scope `read_api`. Select `api` instead when an app makes issues or
   notes.
5. Select **Create project access token**, and copy the token. GitLab shows it
   only once.
6. Paste the token as the API key on the GitLab card in **Settings →
   Connections → Services**.

See [Project access tokens](https://docs.gitlab.com/user/project/settings/project_access_tokens/).
On GitLab.com, project access tokens need the Premium or Ultimate tier. A
[group access token](https://docs.gitlab.com/user/group/settings/group_access_tokens/)
acts in each project of a group, and needs the Owner role in the group. On the
Free tier of GitLab.com, add a
[personal access token](https://docs.gitlab.com/user/profile/personal_access_tokens/)
instead, as a GitLab user that you make for Druks. A personal access token acts
as its user in each project that the user can reach. So add the user only to
the projects that your apps use, with the role Reporter.

GitLab takes each of these tokens in the header
`Authorization: Bearer <token>`. See
[Authentication](https://docs.gitlab.com/api/rest/authentication/). Druks
checks the token with
[`GET /user`](https://docs.gitlab.com/api/users/#retrieve-the-current-user), and
the card shows the username of the user of the token. The user of a project or
group access token is a bot user, such as `project_42_bot_8b1f5a`. GitLab
refuses a token that is not correct, or that expired, with HTTP 401. A token
stops working on its expiration date. Then add a new token, and paste it on the
card.

## What the access token permits

The scope `read_api` reads each project that the user of the token can see. The
scope `api` also writes to these projects, as far as the role of the user
permits. See
[Token scopes](https://docs.gitlab.com/security/tokens/access_token_scopes/).
Druks cannot narrow a token for an app, a step, or a request, so `gitlab` gives
no names for `access`.

Each call of the client below needs a scope of the token, and a role of its
user in the project. See
[Roles and permissions](https://docs.gitlab.com/user/permissions/).

| Calls | Scope | Role |
| --- | --- | --- |
| `list_issues`, `get_issue` | `read_api` | Guest, or Planner for a confidential issue |
| `create_issue` | `api` | Guest |
| `create_issue_note` | `api` | Guest, or Planner on a confidential issue |
| `list_merge_requests`, `get_merge_request` | `read_api` | Reporter |
| `create_merge_request_note` | `api` | Reporter |
| `list_pipelines`, `get_pipeline` | `read_api` | Reporter |
| `download_tarball` | `read_api` | Reporter, or Guest in a public project |

The settings of a project can also let a Guest or a Planner read its merge
requests and its pipelines, and let a Planner comment on its merge requests.
With the role Reporter, the token cannot change code or merge.

A step of an App file that lists `gitlab.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy adds the token only to requests to
`gitlab.com`. The step uses `-H "Authorization: Bearer $GITLAB_API_KEY"`
with `https://gitlab.com/api/v4`. The token never enters the box.

## Receive the events of a project

1. In the project, select **Settings → Webhooks**, then **Add new webhook**.
   You need the Maintainer or Owner role in the project.
2. In **URL**, enter:

   `https://<webhook-host>/_external/gitlab/events/`

3. Select **Generate signing token**, and copy the token. GitLab shows it only
   once.
4. In **Trigger**, select the events that you use: **Push events** for a
   [collection of skills](/configuration#skills), and **Work item events**,
   **Merge request events**, and **Pipeline events** for your apps.
5. Select **Add webhook**.
6. Paste the signing token in **Webhook signing token** on the card.

GitLab signs each delivery with the signing token, as
[Standard Webhooks](https://www.standardwebhooks.com/) describes, and sends the
signature in the header `webhook-signature`. See
[Signing tokens](https://docs.gitlab.com/user/project/integrations/webhooks/#signing-tokens).
Druks checks the signature, and refuses a delivery with no signature, and a
delivery that GitLab signed more than five minutes before. A secret
token, which GitLab sends as it is in the header `X-Gitlab-Token`, does
not sign a delivery, so the card does not take it. GitLab sends each retry of a
delivery with the same `webhook-id`, and Druks deduplicates the deliveries by
it.

The card holds one signing token, and GitLab makes a new token for each
webhook. To receive the events of more projects, give each webhook the same
token with the `signing_token` attribute of the
[Project webhooks API](https://docs.gitlab.com/api/project_webhooks/). On the
Premium or Ultimate tier, a
[group webhook](https://docs.gitlab.com/user/project/integrations/webhooks/#group-webhooks)
sends the events of each project of a group.

The webhook publishes four events:

- `gitlab.issue_changed`, when someone opens, closes, reopens, or updates an
  issue. See
  [Work item events](https://docs.gitlab.com/user/project/integrations/webhook_events/#work-item-events).
- `gitlab.merge_request_changed`, for each action on a merge request, such as
  `open`, `update`, `approved`, `merge`, or `close`. See
  [Merge request events](https://docs.gitlab.com/user/project/integrations/webhook_events/#merge-request-events).
- `gitlab.pipeline_changed`, when the status of a pipeline changes. See
  [Pipeline events](https://docs.gitlab.com/user/project/integrations/webhook_events/#pipeline-events).
- `gitlab.repo_pushed`, when someone pushes to a branch. See
  [Push events](https://docs.gitlab.com/user/project/integrations/webhook_events/#push-events).

Each event carries the `project_id` of the project, and its `project_path`,
such as `acme/web`. A rename or a move changes the path of a project, but not
its ID. `gitlab.issue_changed` carries `issue_iid`, the number of the issue in
the project, and GitLab's `action` and `state`, such as `open` and `opened`.
`gitlab.merge_request_changed` carries `merge_request_iid`, `action`, and
`state`, such as `merge` and `merged`. `gitlab.pipeline_changed` carries
`pipeline_id`, `ref`, `sha`, `status`, such as `failed`, and
`merge_request_iid`, which is empty when the pipeline is not the pipeline of a
merge request. `gitlab.repo_pushed` carries `to_default_branch`, which is true
for a push to the default branch of the project. Druks acknowledges each other
event of GitLab, such as an event of a task or a comment, and publishes nothing
for it.

## GitLab in a Python app

`Gitlab.get_client()`, from `druks.services.gitlab`, gives the client of the
token on GitLab.com. It makes these calls of the
[GitLab REST API](https://docs.gitlab.com/api/rest/). Each call names the
project by its ID, or by its full path, such as `"acme/web"`. It names an issue
or a merge request by its `iid`, its number in the project. A call sends
GitLab's JSON as it is, and returns GitLab's answer.

- `list_issues(project, params=None)`:
  [List all project issues](https://docs.gitlab.com/api/issues/#list-all-project-issues).
  `params` holds GitLab's query parameters, such as `{"state": "opened"}`.
- `get_issue(project, issue_iid)`:
  [Retrieve a project issue](https://docs.gitlab.com/api/issues/#retrieve-a-project-issue)
- `create_issue(project, body)`:
  [Create an issue](https://docs.gitlab.com/api/issues/#create-an-issue), such
  as `{"title": "Fix the login", "labels": "bug"}`
- `create_issue_note(project, issue_iid, body)`:
  [Create an issue note](https://docs.gitlab.com/api/notes/#create-an-issue-note),
  such as `{"body": "The fix is in !16."}`
- `list_merge_requests(project, params=None)`:
  [List project merge requests](https://docs.gitlab.com/api/merge_requests/#list-project-merge-requests).
  With no `state`, GitLab gives the merge requests of each state.
- `get_merge_request(project, merge_request_iid)`:
  [Retrieve a merge request](https://docs.gitlab.com/api/merge_requests/#retrieve-a-merge-request).
  Its `head_pipeline` is the pipeline of the last commit of its source branch.
- `create_merge_request_note(project, merge_request_iid, body)`:
  [Create a merge request note](https://docs.gitlab.com/api/notes/#create-a-merge-request-note)
- `list_pipelines(project, params=None)`:
  [List project pipelines](https://docs.gitlab.com/api/pipelines/#list-project-pipelines),
  each with its `status`
- `get_pipeline(project, pipeline_id)`:
  [Retrieve a single pipeline](https://docs.gitlab.com/api/pipelines/#retrieve-a-single-pipeline)
- `download_tarball(project)`: the gzipped tarball of the default branch.
  See [Retrieve file archive from a repository](https://docs.gitlab.com/api/repositories/#retrieve-file-archive-from-a-repository).

A list call reads each page of the list, 100 objects at a time, and returns the
objects in order. The client reads the next page number from `x-next-page`
or from the next link in the `Link` header. It keeps the original project and
filters and sends the token only to `gitlab.com`. See
[Pagination](https://docs.gitlab.com/api/rest/#pagination). Give a list the
`params` that make it shorter, such as `state`, `updated_after`, or `ref`.

GitLab takes no idempotency key. A create that runs again makes a second issue,
and a note that runs again adds a second note.

When GitLab refuses a request, the client raises `GitlabError`, from
`druks.services.gitlab`. Its message names the request, GitLab's status, and
GitLab's message, such as `404 Project Not Found` for a project that the user
of the token cannot see. For a token that does not have a scope, the message
holds GitLab's error `insufficient_scope` and its description, with HTTP 403.
The client sends each request once, so a 429 of the
[rate limits of GitLab.com](https://docs.gitlab.com/user/gitlab_com/rate_limits/)
raises `GitlabError` too.
