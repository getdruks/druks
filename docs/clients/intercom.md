---
title: "Intercom client"
---

```python
from druks.services.intercom import Intercom

client = await Intercom.get_client()
```

[API reference](https://developers.intercom.com/docs/references/rest-api/api.intercom.io)

- [`search_conversations(body)`](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations/searchconversations)
- [`get_conversation(conversation_id, params=None)`](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations/retrieveconversation)
- [`get_contact(contact_id)`](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/contacts/showcontact)
- [`reply(conversation_id, body)`](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations/replyconversation)

Read the conversation before retrying a reply. A repeat request can post the same message twice.

Errors include `IntercomError`.

[Intercom setup](/services/intercom)
