---
title: "Deepgram client"
---

```python
from druks.services.deepgram import Deepgram

client = await Deepgram.get_client()
```

[API reference](https://developers.deepgram.com/reference/speech-to-text/listen-pre-recorded)

- `transcribe_url(url, params=None)`
- `transcribe_file(content, params=None)`

Pass audio bytes to `transcribe_file` or a reachable URL to `transcribe_url`. A second transcription can incur another charge.

Errors include `DeepgramError`.

[Deepgram setup](/services/deepgram)
