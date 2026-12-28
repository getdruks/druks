---
title: "Replicate client"
---

```python
from druks.services.replicate import Replicate

client = await Replicate.get_client()
```

[API reference](https://replicate.com/docs/reference/http)

- [`create_prediction(version, model_input)`](https://replicate.com/docs/reference/http#predictions.create)
- [`get_prediction(prediction_id)`](https://replicate.com/docs/reference/http#predictions.get)
- [`cancel_prediction(prediction_id)`](https://replicate.com/docs/reference/http#predictions.cancel)

Save the prediction ID. Poll that prediction and copy its output before the result expires.

Errors include `ReplicateError`.

[Replicate setup](/services/replicate)
