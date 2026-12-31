---
title: "Speech to text"
---

## Connect speech to text

Connect an OpenAI-compatible audio API to transcribe voice notes in [WhatsApp](/use/whatsapp) and [Slack](/use/slack).

1. Open **Settings → Connections → Speech To Text**.
2. Enter the server’s base URL, API key and transcription model. For OpenAI, use `https://api.openai.com/v1` and `whisper-1`.
3. Send a short voice note. Druks first checks these values when it processes a note.

Druks rejects files over 25 MiB. Without this service, the agent asks for text.
