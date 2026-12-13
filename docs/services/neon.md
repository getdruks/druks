---
title: "Neon"
description: "Connect a Neon API key to make and delete the branches of one project, and see what the key reaches."
---

Druks has one Neon service: `neon`. It acts with one API key of Neon, on one
Neon project. It is in an installation when an enabled app uses it or
`[services.neon]` in `druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a project

A project-scoped API key reaches one project and no other. Only an admin of
the Neon organization can create one.

1. In the [Neon Console](https://console.neon.tech), switch to the
   organization of the project, and open **Settings → API keys**.
2. Click **Create new**, select **Project-scoped**, and pick the project that
   your apps use. Name the key, such as `druks`.
3. Copy the key. Neon shows it only once.
4. Open the project, then **Settings → General**, and copy the project ID,
   such as `dry-heart-13671059`.
5. Paste the project ID, and the key as the API key, on the Neon card in
   **Settings → Connections → Services**.

Druks checks the key with
[`GET /projects/{project_id}`](https://neon.com/docs/reference/api/projects/get-project),
and the card shows the name of the project. The card refuses a key that cannot
reach the project.

A key works until someone revokes it. Neon refuses a revoked key with HTTP
401. Then paste a new key on the card. See
[Manage API keys](https://neon.com/docs/manage/api-keys).

## What the API key permits

The API key manages the project through the Neon API. It is not a password of
a database. A database takes the password of a Postgres role.

- A project-scoped key has Editor access on its project. It reads, changes,
  and deletes each branch, compute, database, and Postgres role of the
  project, and it gets their connection strings. It cannot delete the project,
  reach another project, or act on the organization.
- A personal key acts as its user, on each project of each organization that
  the user is a member of.
- An organization key has admin access to each project of the organization.

The project ID of the card sends each call of a Python app to that project.
It does not narrow the key. Druks cannot narrow the key for an app, a step, or
a request, so `neon` gives no names for `access`. Paste a project-scoped key.
See [User permissions](https://neon.com/docs/manage/user-permissions) for what
Editor access permits.

A step of an App file that lists `neon.api_key` in `secrets` holds the whole
reach of the key. The secrets proxy puts in the key only on requests to
`console.neon.tech`, so the key never enters the box. The box gets the project
ID of the card as `NEON_PROJECT_ID`.

## Neon in a Python app

`Neon.get_client()`, from `druks.services.neon`, gives the client of the key,
on the project of the card. It makes these calls of the
[Neon API](https://neon.com/docs/reference/api). Each call sends Neon's JSON
as it is, and returns Neon's answer. A call names a branch by its id, such as
`br-wispy-dew-591433`.

- `get_project()`:
  [Retrieve project details](https://neon.com/docs/reference/api/projects/get-project),
  which returns the project
- `list_branches(params=None)`:
  [List branches](https://neon.com/docs/reference/api/branches/list-project-branches)
- `create_branch(body=None)`:
  [Create branch](https://neon.com/docs/reference/api/branches/create-project-branch)
- `get_operation(operation_id)`:
  [Retrieve operation details](https://neon.com/docs/reference/api/operations/get-project-operation),
  which returns the operation
- `get_connection_uri(branch_id, *, database_name, role_name, pooled=False)`:
  [Retrieve connection URI](https://neon.com/docs/reference/api/projects/get-connection-uri),
  which returns the URI
- `delete_branch(branch_id)`:
  [Delete branch](https://neon.com/docs/reference/api/branches/delete-project-branch)

`params` are Neon's query parameters, such as `{"search": "preview/"}`.
`list_branches` reads each page of the list and returns the branches in order.

`create_branch` takes the branch in `branch` of `body`, such as
`{"branch": {"name": "preview/pr-42", "parent_id": "br-wispy-dew-591433"}}`.
Without a `parent_id`, Neon makes the branch from the default branch of the
project. Unless `body` names its `endpoints`, the call asks for one
`read_write` compute, which an app connects to. The answer holds the branch,
its computes, its databases, and the operations that make it. Each database
names the role that owns it in `owner_name`.

Neon documents no idempotency key. A create that runs again makes a second
branch. So make the branch in a step of its own with no `retries`, and keep its
id for the steps that follow. Neon answers a delete of a branch that it
already deleted with no body. Then `delete_branch` returns an empty dict, so a
step that deletes a branch can run again.

Neon makes and deletes a branch in the background. The answers of
`create_branch` and `delete_branch` hold the `operations` that Neon runs.
While an operation runs, Neon can refuse another change to the project with
HTTP 423. Before an app connects to a new branch or deletes it, it calls
`get_operation` for each operation until the `status` is `finished` or
`skipped`. `failed`, `error`, and `cancelled` end an operation that did not
work. Call `get_operation` in a step, and sleep between the calls in
`run_multistep()`, such as `await self.sleep(5, label="Waiting for Neon")`.
See [Poll operation status](https://neon.com/docs/manage/operations#poll-operation-status).

`delete_branch` deletes the branch with its databases, its roles, and its
computes. The call names the branch by its id, never by its name. Neon refuses
to delete the default branch, a protected branch, a branch that has child
branches, and the last root branch of the project. See
[Delete a branch](https://neon.com/docs/manage/branches#delete-a-branch).
The plan of the Neon organization limits the number of branches of a project,
so delete each branch that an app no longer uses. See
[Plans](https://neon.com/docs/introduction/plans#branches).

When Neon refuses a request, the client raises `NeonError`, from
`druks.services.neon`. Its message names the request, Neon's status, and
Neon's error message, such as `cannot delete default branch`. The client sends
each request once. So a 423 while an operation runs, and a 429 of Neon's
[rate limits](https://neon.com/docs/reference/api/key-concepts#rate-limiting),
raise `NeonError` too.

## Connection URIs

A connection URI holds the password of a Postgres role. A child branch has the
roles and the passwords of its parent, unless the parent is a protected branch.
So the URI of a child branch can also open its parent, such as the branch of
production. Druks records what each step returns. So:

- `create_branch` drops `connection_uris` and `roles` from Neon's answer. Those
  fields hold the password of a role.
- Use the URI of `get_connection_uri` in the step that reads it. Return the id
  of the branch from the step, not the URI. Do not log the URI, and do not put
  it in a prompt.

Protect the branch of production. Neon then makes new passwords for the roles
of each child branch of it, and refuses to delete it. Protected branches are on
the paid plans of Neon. See
[Protected branches](https://neon.com/docs/guides/protected-branches).
