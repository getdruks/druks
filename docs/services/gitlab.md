---
title: "GitLab"
---

## Connect an access token

Use a [project token](https://docs.gitlab.com/user/project/settings/project_access_tokens/) to limit access to one project. On GitLab.com this requires Premium or Ultimate.
On the Free plan, use a [personal token](https://docs.gitlab.com/user/profile/personal_access_tokens/) from a dedicated user with the Reporter role in the required projects. A group owner can create a [group token](https://docs.gitlab.com/user/group/settings/group_access_tokens/) for all projects in a group.

1. In the project, select **Settings → Access tokens**, then **Add new token**.
   You need the Maintainer or Owner role in the project.
2. Give the token a name, such as `Druks`, and an expiration date.
3. Select the role **Reporter**.
4. Select the scope `read_api`. Select `api` instead when an app makes issues or
   notes.
5. Select **Create project access token**, and copy the token. GitLab shows it
   only once.
6. Paste the token as the API key on the GitLab card in **Settings → Connections**.

Druks calls [`GET /user`](https://docs.gitlab.com/api/users/#retrieve-the-current-user) to verify the token. For a project or group token, expect a bot username such as `project_42_bot_8b1f5a`. Replace an expired or invalid token if you get HTTP 401.

## Access

Each call needs both a [scope](https://docs.gitlab.com/security/tokens/access_token_scopes/) and a [project role](https://docs.gitlab.com/user/permissions/).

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

[GitLab events](/events/gitlab) · [GitLab client](/clients/gitlab)
