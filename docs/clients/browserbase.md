---
title: "Browserbase client"
---

```python
from druks.services.browserbase import Browserbase

client = await Browserbase.get_client()
```

[API reference](https://docs.browserbase.com/reference/api/overview)

- [`create_session(options=None, *, timeout)`](https://docs.browserbase.com/reference/api/create-a-session)
- [`get_session(session_id)`](https://docs.browserbase.com/reference/api/get-a-session)
- [`get_connect_url(session_id)`](https://docs.browserbase.com/reference/api/get-a-session)
- [`release_session(session_id)`](https://docs.browserbase.com/reference/api/update-a-session)
- [`create_context(body=None)`](https://docs.browserbase.com/reference/api/create-a-context)

Keep the session ID. Protect its connection URL and release the session when you finish. Reuse the context for persistent state.

Errors include `BrowserbaseError`.

[Browserbase setup](/services/browserbase)
