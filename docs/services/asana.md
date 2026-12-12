---
title: "Asana"
description: "Connect a personal access token of Asana, and see what it reaches."
---

Druks has one Asana service: `asana`. It acts with one personal access token
of an Asana user. It is in an installation when an enabled app uses it or
`[services.asana]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a personal access token

The token acts as the user who creates it. So make an Asana user for your
apps, and add that user only to the projects that your apps use. Then sign in
to Asana as that user.

1. Open Asana's [developer console](https://app.asana.com/0/my-apps), and click
   **+ Create new token**.
2. Give the token a name, such as `Druks`, and click **Create token**.
3. Copy the token. Asana shows it only once. Paste it as the API key on the
   Asana card in **Settings → Connections → Services**.

Druks checks the token with
[`GET /users/me`](https://developers.asana.com/reference/getuser), and the card
shows the email of the user and the name of each workspace of the user.

Asana keeps a token until the user deauthorizes it in the developer console.
An admin of an Enterprise+ organization can change how tokens work, in
**Manage apps**. When Asana refuses the token with HTTP 401, paste a new token
on the card.

## What the token permits

The token has the permissions of the user, in each workspace and organization
of the user. See
[Authentication](https://developers.asana.com/docs/authentication). A project
ID does not narrow the token: an app reaches each project that the user can
open. Druks cannot narrow the token for an app, a step, or a request, because
Asana gives no personal access token with less. So `asana` gives no names for
`access`. Give the user of the token only the projects that your apps need.

A step of an App file that lists `asana.api_key` in `secrets` holds the whole
reach of the token. The secrets proxy puts in the token only on requests to
`app.asana.com`, so the token never enters the box.

## Asana in a Python app

`Asana.get_client()`, from `druks.services.asana`, gives the client of the
token. It makes these calls of the
[Asana API](https://developers.asana.com/reference/rest-api-reference). Each
call sends Asana's JSON as it is, and returns Asana's answer:

- `list_workspaces()`:
  [Get multiple workspaces](https://developers.asana.com/reference/getworkspaces)
- `list_projects(workspace_gid, params=None)`:
  [Get all projects in a workspace](https://developers.asana.com/reference/getprojectsforworkspace)
- `list_tasks(project_gid, params=None)`:
  [Get tasks from a project](https://developers.asana.com/reference/gettasksforproject)
- `create_task(body)`:
  [Create a task](https://developers.asana.com/reference/createtask)
- `update_task(task_gid, body)`:
  [Update a task](https://developers.asana.com/reference/updatetask), which
  changes only the fields that `body` names
- `create_comment(task_gid, body)`:
  [Create a story on a task](https://developers.asana.com/reference/createstoryfortask).
  Asana calls a comment a story.

A call names a workspace, a project, or a task by its gid. A body holds the
task or the comment in `data`, such as
`{"data": {"name": "Write the release notes", "projects": ["1202"]}}`. A task
names its assignee, and the gid of each custom field with its value, in `data`
too. An answer holds the object in `data`.

`params` are Asana's query parameters. Asana gives compact objects, with few
fields. Name the fields that you need in `opt_fields`, such as
`{"opt_fields": "name,assignee.name,custom_fields"}`. With
`{"completed_since": "now"}`, `list_tasks` gives only the tasks that are not
complete. The list calls read each page of the list, 100 objects at a time,
and return the objects in order.

Asana documents no idempotency key. A create that runs again makes a second
task, and a comment that runs again adds a second comment. A step that stops
after Asana made the task runs again. So make a task in a step of its own with
no `retries`, and keep its gid for the steps that follow.

When Asana refuses a request, the client raises `AsanaError`, from
`druks.services.asana`. Its message names the request, Asana's status, and
Asana's error messages. Asana answers with HTTP 403 when the user of the token
cannot open an object of the request. See
[Errors](https://developers.asana.com/docs/errors). The client sends each
request once, so a 429 of the
[rate limits](https://developers.asana.com/docs/rate-limits) raises `AsanaError`
too.
