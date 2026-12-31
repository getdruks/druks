---
title: "ElevenLabs client"
---

```python
from druks.services.elevenlabs import Elevenlabs

client = await Elevenlabs.get_client()
```

[API reference](https://elevenlabs.io/docs/api-reference/introduction)

- [`list_voices(params=None)`](https://elevenlabs.io/docs/api-reference/voices/search)
- [`list_models()`](https://elevenlabs.io/docs/api-reference/models/list)
- [`create_speech(voice_id, text, options=None, *, model_id, output_format)`](https://elevenlabs.io/docs/api-reference/text-to-speech/convert)
- [`stream_speech(voice_id, text, options=None, *, model_id, output_format)`](https://elevenlabs.io/docs/api-reference/text-to-speech/stream)

Select a voice and model before generating speech. Repeating a stream can incur a second charge.

Errors include `ElevenlabsError`.

[ElevenLabs setup](/services/elevenlabs)
