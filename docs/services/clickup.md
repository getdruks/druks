---
title: "ClickUp"
description: "Connect a personal API token of ClickUp, and see what it reaches."
---

Druks has one ClickUp service: `clickup`. It acts with one personal API token
of a ClickUp account. It is in an installation when an enabled app uses it or
`[services.clickup]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a personal API token

ClickUp gives a personal API token to a person, not to a workspace. Pick the
person that your apps act as.

1. Sign in to ClickUp as that person. Click the avatar in the upper-right
   corner, then **Settings**. In the sidebar, click **Apps**.
2. Under **API Token**, click **Generate**, then **Copy**. The token starts
   with `pk_`. See
   [Authentication](https://developer.clickup.com/docs/authentication).
3. Paste the token as the API key on the ClickUp card in
   **Settings → Connections → Services**.

Druks checks the token with
[`GET /api/v2/user`](https://developer.clickup.com/reference/getauthorizeduser),
and the card shows the username and the email of the person. A personal token
does not expire.

## What the token permits

The token acts as the person who made it, in each workspace of the person. In
a workspace, it can do what that person can do. Druks cannot narrow it for an
app, a step, or a request, because ClickUp gives a personal token no scopes. So
`clickup` gives no names for `access`. To limit what your apps reach, make the
token as a person who reaches only the spaces and the lists that your apps use.

A step of an App file that lists `clickup.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`api.clickup.com`, so the token never enters the box. The step sends the token
in the `Authorization` header as it is, with no `Bearer`.

## ClickUp in a Python app

`Clickup.get_client()`, from `druks.services.clickup`, gives the client of the
token. It makes these calls of the
[ClickUp API](https://developer.clickup.com/reference), version 2. Each call
sends ClickUp's JSON as it is, and returns ClickUp's answer:

- `list_workspaces()`:
  [Get Authorized Workspaces](https://developer.clickup.com/reference/getauthorizedteams)
- `list_spaces(workspace_id)`:
  [Get Spaces](https://developer.clickup.com/reference/getspaces)
- `list_folders(space_id)`:
  [Get Folders](https://developer.clickup.com/reference/getfolders)
- `list_lists(folder_id)`:
  [Get Lists](https://developer.clickup.com/reference/getlists), the lists of
  a folder
- `list_folderless_lists(space_id)`:
  [Get Folderless Lists](https://developer.clickup.com/reference/getfolderlesslists),
  the lists of a space that are in no folder
- `get_list(list_id)`:
  [Get List](https://developer.clickup.com/reference/getlist), with the
  statuses of the list
- `list_custom_fields(list_id)`:
  [Get List Custom Fields](https://developer.clickup.com/reference/getaccessiblecustomfields)
- `list_tasks(list_id, params=None)`:
  [Get Tasks](https://developer.clickup.com/reference/gettasks)
- `get_task(task_id)`:
  [Get Task](https://developer.clickup.com/reference/gettask)
- `create_task(list_id, body)`:
  [Create Task](https://developer.clickup.com/reference/createtask)
- `update_task(task_id, body)`:
  [Update Task](https://developer.clickup.com/reference/updatetask)
- `set_custom_field_value(task_id, field_id, body)`:
  [Set Custom Field Value](https://developer.clickup.com/reference/setcustomfieldvalue)
- `create_task_comment(task_id, body)`:
  [Create Task Comment](https://developer.clickup.com/reference/createtaskcomment)

Each call names a workspace, a space, a folder, a list, a task, or a custom
field by its ID. ClickUp's API v2 calls a workspace a team, so the ID of a
workspace is the `id` of a team from `list_workspaces`. See
[ClickUp API v2 and v3 Terminology](https://developer.clickup.com/docs/general-v2-v3-api).

`list_tasks` reads each page of 100 tasks, and returns the tasks in order.
`params` holds the other query parameters of Get Tasks, such as
`{"statuses[]": ["to do"]}`. ClickUp leaves out closed tasks, unless `params`
holds `"include_closed": True`. It gives only the tasks whose home list is
`list_id`.

The `status` of a task is the name of a status of its list, such as `to do`.
`get_list` gives the statuses of the list. `create_task` sets custom fields in
`custom_fields` of `body`. `update_task` changes no custom field: set each one
with `set_custom_field_value`, whose `body` holds the `value`.
`list_custom_fields` gives the ID and the type of each custom field of a list.

ClickUp takes no idempotency key. A `create_task` or a `create_task_comment`
that runs again makes a second task or a second comment. So create a task or a
comment in a step of its own with no `retries`.

When ClickUp refuses a request, the client raises `ClickupError`, from
`druks.services.clickup`. Its message names the request, and ClickUp's status,
error code, and error. The client sends each request once, so a 429 of the
[rate limits](https://developer.clickup.com/docs/rate-limits) raises
`ClickupError` too. On the Free Forever, Unlimited, and Business plans, ClickUp
allows a token 100 requests a minute.
