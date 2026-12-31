---
title: "Asana"
---

## Connect a personal access token

Sign in as a dedicated Asana user. Add this user only to projects your apps need.

1. Open Asana's [developer console](https://app.asana.com/0/my-apps), and click
   **+ Create new token**.
2. Give the token a name, such as `Druks`, and click **Create token**.
3. Copy the token. Asana shows it only once. Paste it as the API key on the
   Asana card in **Settings → Connections**.

Druks checks the token with
[`GET /users/me`](https://developers.asana.com/reference/getuser), and the card
shows the email of the user and the name of each workspace of the user.

If Asana returns HTTP 401, check whether the owner revoked the token. Enterprise+ admins can restrict tokens under **Manage apps**.

## Access

The token inherits the [user’s permissions](https://developers.asana.com/docs/authentication) across all workspaces. Passing a project ID selects the target for one call. The same token can access other projects the user can open.

[Asana client](/clients/asana)
