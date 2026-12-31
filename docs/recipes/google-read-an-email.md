---
title: "Google · Read an email"
---

**This workflow reads new mail even when a filter skips the Inbox.** [Filter by sender](/recipes/google-watch-gmail) to limit it.

[Connect Gmail](/services/google) and allow the workflow on your sign-in. Only you can open the [run](/build/yaml/sign-in-events). Later steps can expose the text in shared records or messages.

```yaml
apiVersion: druks/v1
kind: Workflow
name: read-new-mail
runs:
  onEvent:
    gmail.email_received: {}
inputs:
  - {name: account, type: gmail}
  - {name: message_id, type: text, optional: true}
steps:
  - name: read
    needs: [message_id]
    call: gmail.get_message
    access: [gmail.read]
    with:
      message_id: "{{ workflow.message_id }}"
    outputs:
      - {name: body, type: markdown, optional: true}
```

Later steps can read `workflow.body` (plain text, text from HTML or null). A deleted email causes the step to fail.

Other [outputs](/build/yaml/call) include `message_id`, `thread_id`, `sender`, `recipients`, `subject` and `snippet`.

[Read the full thread](/recipes/google-read-a-thread) · [Send an email](/recipes/google-send-an-email)
