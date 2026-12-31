---
title: "Google Drive client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.google_drive import GoogleDrive

client = await GoogleDrive.get_client(connection)
```

[API reference](https://developers.google.com/workspace/drive/api/reference/rest/v3)

- `list_files(params=None)`
- `get_file(file_id, params=None)`
- `get_file_metadata(file_id)`
- `get_file_content(file_id)`
- `download_file(file_id)`
- `export_file(file_id, mime_type)`
- `upload_file(metadata, content, mime_type)`
- [`list_changes(position, *, params=None, limit=50)`](https://developers.google.com/workspace/drive/api/reference/rest/v3/changes/list)
- `list_new_files(position, *, folder=None)`
- `get_folder_id(folder)`

Use `get_file_content` for a streamed Druks file or `download_file` for bytes. Export native Google documents with `export_file`. Preserve the position returned by a change query.

Errors include `GoogleError`.

[Google setup](/services/google)
