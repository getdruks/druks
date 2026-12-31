---
title: "Google · Watch Google Drive"
---

Use `google-drive-new-files` for new uploads and documents in My Drive and folders shared with the user. It excludes shared drives, folders, trashed files and removed files. Sharing, moving or editing an existing file does not create a new file.

1. As an admin, enable the [Drive API](https://developers.google.com/workspace/drive/api/reference/rest/v3) and [connect Google Drive](/services/google).
2. In the [workflow editor](/build/editor), choose **Google Drive → A new file is added**. Add a step, such as sorting a receipt by filename. [Save and load the workflow](/operate/install-files).
3. As the Drive user, sign in under **Settings → Connections → Google Drive**. Allow the workflow. Reconnect if the sign-in lacks `google_drive.read` (`drive.readonly`).
4. [Check the first poll](/fix/triggers#check-the-first-poll). Upload a new file to test the workflow.

The editor adds `account` (type `google_drive`) and an optional input for each field of `google_drive.file_created` that a step reads.

| Field | Value |
| --- | --- |
| `file_id` | Drive file ID |
| `name` | Name of the file |
| `mime_type` | MIME type of the file, such as `application/pdf` |
| `folder_id` | ID of the folder that holds the file, or null when the person cannot see that folder |
| `owner` | Email address of the owner of the file, or null |
| `url` | Link that opens the file in Google Drive |

To select only PDFs, use the **YAML** tab.

```yaml
runs:
  onEvent:
    google_drive.file_created:
      when: "{{ event.mime_type == 'application/pdf' }}"
```

## Watch one folder

To limit one workflow to a folder, filter on `event.folder_id`. To limit **every workflow** that uses this event, install this [Watcher file](/build/yaml/watcher) on the server. It replaces the built-in watcher and starts with a new position.

```yaml
apiVersion: druks/v1
kind: Watcher
name: acme-drive-receipts
watches: google_drive
access: [google_drive.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: google_drive.file_created
  label: A new file is added to Google Drive
  fields: [file_id, name, mime_type, folder_id, owner, url]
call: google_drive.list_new_files
with:
  folder: Receipts
```

Each poll looks up the folder in the signed-in user’s Drive. If it is missing, the poll returns no files and resets the starting time. If two folders share a name, the poll fails. Use the folder ID to avoid ambiguity.

## When the watcher delivers files

Druks polls every five minutes. All workflows for one sign-in share the position. The first successful poll records the current position and the time of Google’s response. Only files with a later `createdTime` count. Files created in that same second are excluded.

Each later poll reads up to 1,000 changes and returns up to 50 new files. When it catches up, Druks advances the starting time to the last change.

After a pause, polling resumes from the saved position. HTTP 410 resets the position to now. Files created during the gap are lost to the watcher even if edited later. A revoked sign-in requires the owner to reconnect.

[Read a file](/recipes/google-read-a-drive-file) · [Poll failures](/build/yaml/poll) · [Retry behavior](/build/yaml/watcher)
