---
title: "Dropbox"
---

## Connect a Dropbox app

1. In the [Dropbox App Console](https://www.dropbox.com/developers/apps), create an app with **Scoped access**. Use **App folder** for files under `Apps/<app name>` or **Full Dropbox** for all the user’s files.
2. On the **Settings** tab, under **OAuth 2**, add the redirect URI
   `https://<dashboard-host>/api/oauth/callback`.
3. On the **Permissions** tab, enable `account_info.read`,
   `files.metadata.read`, `files.metadata.write`, `files.content.read`, and
   `files.content.write`, and submit them. A sign-in asks for `account_info.read` and for each scope that
   an enabled app declares.
4. Paste the **App key** as the client ID and the **App secret** as the client
   secret on the card in **Settings → Connections**.
5. Each user opens the Dropbox card and connects their account.

Druks requests offline access and displays the [connected account](https://www.dropbox.com/developers/documentation/http/documentation#users-get_current_account).
If a refresh fails with `invalid_grant`, reconnect Dropbox.

## Access

Use Dropbox in a Python app or [Watcher file](/build/yaml/watcher).
Dropbox uses two hosts. A Druks sandbox supports only one host per sign-in.
YAML steps reject Dropbox in `access` and `secrets`. Chat sandboxes cannot use the sign-in.

| Grant | Dropbox scopes | Permission |
| --- | --- | --- |
| `dropbox.read` | `files.metadata.read`, `files.content.read` | List folders and read files and metadata |
| `dropbox.write` | Read scopes plus `files.metadata.write`, `files.content.write` | Also upload, change and delete files and folders |

[Dropbox client](/clients/dropbox)
