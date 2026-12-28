---
title: "When Google refuses a request"
---

A Python client raises `GoogleError` from `druks.services.google`. Check `status_code`.

- With an HTTP status, such as 404, read the request and Google’s message. Check the resource ID and the [connected account](/services/google).
- With `None`, check the inputs first. For example, the [Google Search Console client](/clients/google-search-console) rejects `rowLimit=0` before sending a request.
