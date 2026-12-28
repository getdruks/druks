---
title: "Google · Read a Gmail thread"
---

Use `gmail.get_thread` to read a conversation from its first message. For one message, [read an email](/recipes/google-read-an-email).

Add this step to a workflow on a record with an [`owner` user field](/build/yaml/as-user) and a `thread` text field that holds a Gmail thread ID. The owner must allow the app to [read Gmail](/services/google). Anyone with access to this shared record can read the result.

```yaml
steps:
  - name: read
    call: gmail.get_thread
    actor: owner
    access: [gmail.read]
    with:
      thread_id: "{{ record.thread }}"
    outputs:
      - {name: conversation, type: markdown, from: body}
      - {name: thread_subject, type: text, from: subject, optional: true}
      - {name: last_sender, type: text}
```

`workflow.conversation` lists messages oldest first, with sender, recipients, UTC time and text. It excludes drafts. `thread_subject` comes from the first message and can be empty. `last_sender` identifies the sender of the last message. A deleted thread fails the step.

[Send a reply](/recipes/google-send-an-email)
