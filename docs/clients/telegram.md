---
title: "Telegram client"
---

```python
from druks.services.telegram import Telegram

client = await Telegram.get_client()
```

[API reference](https://core.telegram.org/bots/api)

- `get_me()`
- [`send_message(chat_id, text, params=None)`](https://core.telegram.org/bots/api#sendmessage)
- [`edit_message_text(chat_id, message_id, text, params=None)`](https://core.telegram.org/bots/api#editmessagetext)
- [`send_document(chat_id, file_name, content, params=None)`](https://core.telegram.org/bots/api#senddocument)
- [`set_webhook(allowed_updates, params=None)`](https://core.telegram.org/bots/api#setwebhook)
- [`delete_webhook(params=None)`](https://core.telegram.org/bots/api#deletewebhook)

Keep the chat and message IDs for edits. A repeated send can add a second message.

Errors include `TelegramError`.

[Telegram setup](/services/telegram)
