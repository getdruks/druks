---
title: "Forgejo client"
---

```python
from druks.services.forgejo import Forgejo

client = await Forgejo.get_client()
```

[API reference](https://forgejo.org/docs/latest/user/api-usage/)

- `get_repo(repo)`
- `download_tarball(repo)`

Pass `repo` as `owner/name`. `download_tarball` reads the current default branch. The contents can change between calls.

Errors include `ForgejoError`.

[Forgejo setup](/services/forgejo)
