---
title: "TikTok · Reply to a comment"
---

**This workflow sends a real direct message for each high-intent comment.** Set up the [TikTok connection](/services/tiktok) and [comment events](/events/tiktok) first.

```yaml
apiVersion: druks/v1
kind: Workflow
name: answer-tiktok-comment
runs:
  onEvent:
    tiktok.high_intent_comment_received: {}
inputs:
  - {name: account, type: text}
  - {name: comment_id, type: text}
steps:
  - name: answer_in_private
    once: true
    call: tiktok.send_private_reply
    with:
      account: "{{ workflow.account }}"
      comment_id: "{{ workflow.comment_id }}"
      text: Thanks for your comment! How can we help?
    outputs:
      - {name: reply_id, type: text}
```

Both calls return `reply_id`.

- [Private reply](https://business-api.tiktok.com/portal/docs/send-a-message-to-a-conversation/v1.3) — `send_private_reply(account, comment_id, text)` requires a high-intent comment.
- [Public reply](https://business-api.tiktok.com/portal/docs/reply-to-an-existing-comment-on-an-owned-video/v1.3) — `reply_to_comment(account, post_id, comment_id, text)` also needs `post_id` from `tiktok.comment_received`.

`account` is the business ID from the event. TikTok errors include a code and message. Check the conversation before [retrying a send](/build/yaml/call#interrupted-calls).
