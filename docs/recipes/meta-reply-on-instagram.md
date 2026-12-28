---
title: "Meta · Reply on Instagram"
---

**This workflow sends a real private message for every new incoming comment.** It uses the installation’s [Instagram connection](/services/instagram). Set up [comment events](/events/instagram) first.

```yaml
apiVersion: druks/v1
kind: Workflow
name: answer-a-comment
runs:
  onEvent:
    instagram.message_received:
      when: "{{ event.direction == 'in' and event.kind == 'comment' }}"
inputs:
  - {name: account, type: text, optional: true}
  - {name: comment_id, type: text, optional: true}
steps:
  - name: send_private
    needs: [comment_id]
    once: true
    call: instagram.send_private_reply
    with:
      account: "{{ workflow.account }}"
      comment_id: "{{ workflow.comment_id }}"
      text: "Thanks for your comment! How can we help?"
    outputs:
      - {name: message_id, type: text}
```

- `send_private_reply(account, comment_id, text)` sends `text` in a message to
  the person who wrote the comment, as a
  [private reply](https://developers.facebook.com/documentation/instagram-platform/private-replies).
- `reply_to_comment(account, comment_id, text)` posts a public
  [reply](https://developers.facebook.com/documentation/instagram-platform/comment-moderation).

Both calls return `message_id`. A missing account stops the run before the call. If Meta refuses, the error shows why. Check the conversation before [retrying an interrupted send](/build/yaml/call#interrupted-calls).
