---
title: "When Graph refuses a request"
---

A Python client raises `MicrosoftError` from `druks.services.microsoft`. Inspect the request and Graph’s message.

- `status_code` is the HTTP status, such as 410. If it is `None`, the client may have rejected a request locally. For example, it refuses pagination links outside Graph.
- `code` is the most specific error code, such as `ErrorItemNotFound`. It uses `innerError` when available and stays empty when no error code was supplied.

[Check Microsoft sign-in and permissions](/services/microsoft).
