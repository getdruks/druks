---
title: "Docusign client"
---

Pass the user’s [connected account](/build/python/oauth#read-a-connection) as `connection`.

```python
from druks.services.docusign import Docusign

client = await Docusign.get_client(connection)
```

[API reference](https://developers.docusign.com/docs/esign-rest-api/)

- [`create_envelope(envelope, *, transaction_id)`](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/create/)
- [`send_envelope(envelope_id)`](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/update/)
- [`get_envelope(envelope_id)`](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopes/get/)
- [`read_document(envelope_id, document_id="combined")`](https://developers.docusign.com/docs/esign-rest-api/reference/envelopes/envelopedocuments/get/)

Creating an envelope saves a draft. Reuse its `transaction_id` for retries. Call `send_envelope` with the returned `envelopeId` when the draft is ready.

Errors include `DocusignError`.

[Docusign setup](/services/docusign)
