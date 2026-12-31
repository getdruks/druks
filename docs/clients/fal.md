---
title: "fal client"
---

```python
from druks.services.fal import Fal

client = await Fal.get_client()
```

[API reference](https://fal.ai/docs/api-reference/inference-api)

- [`submit_request(model_id, model_input)`](https://fal.ai/docs/api-reference/inference-api/queue/submit)
- [`get_request_status(model_id, request_id, *, logs=False)`](https://fal.ai/docs/api-reference/inference-api/queue/status)
- [`get_request_result(model_id, request_id)`](https://fal.ai/docs/api-reference/inference-api/queue/result)
- [`cancel_request(model_id, request_id)`](https://fal.ai/docs/api-reference/inference-api/queue/cancel)

Keep the request ID. Poll the queue and fetch the result when it is ready. Resubmission starts another request.

Errors include `FalError`.

[fal setup](/services/fal)
