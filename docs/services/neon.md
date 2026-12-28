---
title: "Neon"
---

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
   **Settings → Connections**.

Druks checks the key with
[`GET /projects/{project_id}`](https://neon.com/docs/reference/api/projects/get-project),
and the card shows the name of the project. The card refuses a key that cannot
reach the project.

A key works until someone revokes it. Neon refuses a revoked key with HTTP
`401`. Then paste a new key on the card. See
[Manage API keys](https://neon.com/docs/manage/api-keys).

## Access

Use the API key to manage Neon resources. Database connections require a Postgres role password.

- A project-scoped key has Editor access on its project. It reads, changes,
  and deletes each branch, compute, database, and Postgres role of the
  project, and it gets their connection strings. It cannot delete the project,
  reach another project, or act on the organization.
- A personal key acts as its user, on each project of each organization that
  the user is a member of.
- An organization key has admin access to each project of the organization.

The project ID selects the target for Python calls. Only the key’s [permissions](https://neon.com/docs/manage/user-permissions) limit access.

## Connection URIs

**Keep connection URIs out of logs, prompts and step results.** They include a Postgres password.
A child branch can inherit the production password. [Protect the production branch](https://neon.com/docs/guides/protected-branches) so Neon generates new passwords for child branches.

Druks removes `connection_uris` and `roles` from `create_branch` results.
Call `get_connection_uri` in the step that uses the database. Return only the branch ID.

[Neon client](/clients/neon)
