---
title: "Dropbox client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.dropbox import Dropbox

client = await Dropbox.get_client(connection)
```

[API reference](https://www.dropbox.com/developers/documentation/http/documentation)

- `list_folder(path)`
- `get_metadata(path)`
- `download(path)`
- `upload(path, content, mode="add")`

Check the upload mode and the existing path before retrying. Use the metadata to identify the intended revision.

Errors include `DropboxError`.

[Dropbox setup](/services/dropbox)
