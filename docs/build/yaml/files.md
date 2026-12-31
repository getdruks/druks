---
title: "Store files in a row"
---

A `file` field holds one file. This App file fragment copies an uploaded asset and changes its filename.

```yaml
records:
  - name: Creative
    fields:
      - {name: title, type: text, key: true}
      - {name: asset, type: file, editable: true}
workflows:
  - name: copy_creative
    record: Creative
    runs:
      onRecordAdd: true
    inputs:
      - {name: asset, optional: true}
    steps:
      - name: copy_asset
        needs: [asset]
        shell: python
        run: |
          import json
          import shutil
          import sys

          asset = json.load(sys.stdin)["record"]["asset"]
          shutil.copy(asset["path"], "copy-" + asset["name"])
          print(json.dumps({"asset": "copy-" + asset["name"]}))
        outputs:
          - {name: asset}
```

## Upload a file

The add form shows an upload because the `onRecordAdd` workflow accepts an `asset` input. The edit form shows it because the field is editable. Browser uploads are limited to 25 MiB.

For an API request, supply the ID of a file uploaded to this app or saved by one of its steps. A missing, deleted or unrelated file returns HTTP 422.

## Read the contents

Prompts, templates and scripts can read file metadata from `record.asset` or `workflow.asset`. The available fields are `id`, `name`, `size` and `content_type`.

For a script to read the file itself, list the record field in `needs`. You can follow one link, such as `creative.asset`. Druks copies the file into the sandbox and adds `path`. An agent instruction receives only metadata.

## Save a result

Return an absolute path or a path relative to the script’s working directory. This also applies to files in child rows. Druks stores the file before it closes the sandbox. A missing file fails the step. The browser upload limit does not apply here.

- Return the original file object to keep it. Return null to clear the field.
- A [client call](/build/yaml/call) can accept or return a file. A `file` output cannot use `value`.
- Only apps own files. Standalone Workflow and Step files cannot declare the `file` type.

Each new file gets a new ID. Replay reuses the saved ID of a completed step. App users can open `/api/files/<id>`. If someone deletes the file, the row shows **The file is gone.**
