---
title: "Dropbox"
description: "Connect a Dropbox app, and see what each sign-in permits."
---

Druks has one Dropbox service that people sign in to: `dropbox`. It is in an
installation when an enabled app uses it or `[services.dropbox]` in
`druks.toml` turns it on. See
[Services of Druks](/configuration#services-of-druks).

## Connect a Dropbox app

Create the app of the card in the
[Dropbox App Console](https://www.dropbox.com/developers/apps):

1. Create an app with **Scoped access** and the access type **Full Dropbox**.
2. On the **Settings** tab, under **OAuth 2**, add the redirect URI
   `https://<dashboard-host>/api/oauth/callback`.
3. On the **Permissions** tab, enable `account_info.read`,
   `files.metadata.read`, `files.metadata.write`, `files.content.read`, and
   `files.content.write`, and submit them. A sign-in asks for `account_info.read` and for each scope that
   an enabled app declares.
4. Paste the **App key** as the client ID and the **App secret** as the client
   secret on the card in **Settings → Connections → Services**.

A sign-in asks Dropbox for offline access, so Dropbox gives a refresh token.
Druks reads the signed-in account from
[`users/get_current_account`](https://www.dropbox.com/developers/documentation/http/documentation#users-get_current_account).
The email and the name label the sign-in, and the account id names it. When
Dropbox refuses a refresh with `invalid_grant`, such as after the person
disconnects the app in their Dropbox account, Druks revokes the sign-in. The
person then signs in again in Settings.

## What each sign-in permits

| Service | Host | Name in `access` | Scope of Dropbox | What it permits |
| --- | --- | --- | --- | --- |
| `dropbox` | None | `dropbox.read` | `files.metadata.read`, `files.content.read` | List folders, and read files and their metadata |
| `dropbox` | None | `dropbox.write` | `files.metadata.read`, `files.metadata.write`, `files.content.read`, `files.content.write` | Read, upload, change, and delete files and folders, and change their metadata |

The scopes limit what a token can do, and the access type of the Dropbox app
limits which files it reaches. With Full Dropbox access, a token reaches each
file that the person has. An app with App folder access reaches only the folder
`Apps/<app name>`.

A Dropbox sign-in stays on the app server. Dropbox answers on two hosts, and a
box sends a sign-in to one host only, so `dropbox` declares no host. The check
refuses it in the `access` and the `secrets` of a step, and no chat sandbox gets
it. A Python app and a [Watcher file](/manifest-files#a-watcher-file) use it.

## Dropbox in a Python app

`Dropbox.get_client(connection)`, from `druks.services.dropbox`, gives the
client of a sign-in. It makes these calls of the
[Dropbox API](https://www.dropbox.com/developers/documentation/http/documentation):

- `list_folder(path)`, which returns the entries of each page of the folder.
  The path `""` is the top folder that the app reaches.
- `get_metadata(path)`
- `download(path)`, which returns the metadata of the file and its content
- `upload(path, content, mode="add")`, which writes the file in one request
  and returns its metadata. `mode` is a write mode of Dropbox: `"add"`,
  `"overwrite"`, or `{".tag": "update", "update": rev}`.

[`files/upload`](https://www.dropbox.com/developers/documentation/http/documentation#files-upload)
runs with `autorename` off. A step that runs again with the same bytes gets the
metadata of the file, and Dropbox writes nothing. Other bytes at the path in the
mode `"add"` make Dropbox refuse the upload with `path/conflict`. To replace a
file, pass `mode="overwrite"`.

When Dropbox refuses a request, the client raises `DropboxError`, from
`druks.services.dropbox`. Its message names the request, and Dropbox's status
and `error_summary`.
