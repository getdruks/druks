---
title: "Google · Send an email"
---

**Approve sends a real email.** Anyone with app access can approve mail from the [selected owner’s account](/build/yaml/as-user). Use a [test Gmail account](/services/google).

```yaml
apiVersion: druks/v1
kind: App
name: outbox
records:
  - name: Letter
    fields:
      - {name: reference, type: text, key: true}
      - {name: owner, type: user}
      - {name: email, type: text}
      - {name: subject, type: text}
      - {name: draft, type: markdown}
      - {name: approval, type: approval, of: [email, subject, draft]}
      - {name: thread, type: text}
workflows:
  - name: send_letter
    record: Letter
    runs: {onRecordAdd: true}
    inputs:
      - {name: owner}
      - {name: email}
      - {name: subject}
      - {name: draft}
    steps:
      - {name: review, ask: [email, subject, draft], approves: approval}
      - name: send
        needs: [approval]
        once: true
        call: gmail.send_message
        actor: owner
        access: [gmail.compose]
        with:
          to: "{{ record.email }}"
          subject: "{{ record.subject }}"
          body: "{{ record.draft }}"
        outputs:
          - {name: thread, from: thread_id}
```

1. [Install the App file](/operate/install-files). [Restrict **Outbox** to your test team](/operate/teams), then allow it on your test Gmail sign-in.
2. Select **Add letter**. Enter a unique reference, select yourself as owner and enter your own email address. Add a subject and draft.
3. Review the saved recipient, subject and body. **Reject** ends the run. **Approve** [confirms those values](/build/yaml/approval#an-approval-in-a-row). The send step checks the approval again.
4. Check Sent and the thread ID on the letter.

The call returns `message_id` and `thread_id`. Check Sent before retrying an [interrupted call](/build/yaml/call#interrupted-calls). A manual retry can send another copy.

## Message options

If you add recipients or an attachment, include them in the review. Separate addresses in `to` with commas. Use plain text for `body` and a blank line between paragraphs. Set `cc` to a list of addresses. Use `attachment` for one [file](/build/yaml/files) up to 25 MB.

Add `gmail.read` to `access` for either option below.

- `thread_id` replies to the last message in a [thread](/recipes/google-read-a-thread). Keep the same subject and specify the recipient.
- `has_signature: true` appends the sender’s default signature for new mail if one exists.
