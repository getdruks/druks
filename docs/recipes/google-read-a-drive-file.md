---
title: "Google · Read a Drive file"
---

`google_drive.get_file_metadata` and `google_drive.get_file_content` take the ID of a
file in `file_id`. Both calls need `google_drive.read` for a file that the person
can open. For a file that the OAuth client made, `google_drive.files` also
works. Druks uses the owner’s sign-in on the server. The token stays outside the sandbox.

For this App file fragment, use a record with `owner` (user), `file_id` (text), `asset` (file) and `drive_checksum` (text). Druks skips trashed files and files with a missing or unchanged checksum.

```yaml
steps:
  - name: check
    actor: owner
    access: [google_drive.read]
    call: google_drive.get_file_metadata
    with:
      file_id: "{{ record.file_id }}"
    outputs:
      - {name: checksum, type: text, optional: true}
      - {name: is_trashed, type: boolean}
  - name: compare
    outputs:
      - name: changed
        type: boolean
        value: "{{ not workflow.is_trashed and workflow.checksum != record.drive_checksum }}"
  - name: fetch
    needs: [changed, checksum]
    actor: owner
    access: [google_drive.read]
    call: google_drive.get_file_content
    with:
      file_id: "{{ record.file_id }}"
    outputs:
      - {name: asset}
      - {name: drive_checksum, value: "{{ workflow.checksum }}"}
```

`get_file_metadata` gives `name`, `mime_type`, `size` in bytes, `checksum` (MD5),
`modified_at` and `is_trashed`. When Drive gives no size or checksum, that
value is null.

`get_file_content` gives one [file](/build/yaml/files) with its
name and content type. A native Google document has no content to download.
The call fails. [Export the document](https://developers.google.com/workspace/drive/api/guides/manage-downloads)
first.

[Google setup](/services/google)
