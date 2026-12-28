---
title: "Microsoft · Watch Outlook Mail"
---

The built-in `outlook-mail-new-emails` watcher checks the Inbox. It reads a preview without fetching full messages or attachments.

1. As an admin, [connect Outlook Mail](/services/microsoft).
2. In the [workflow editor](/build/editor), choose **Outlook Mail → A new email arrives**. Add a step, such as sorting requests by subject. [Save and load the workflow](/operate/install-files).
3. As the mailbox owner, sign in under **Settings → Connections → Outlook Mail**. Allow the workflow. Reconnect if the sign-in lacks `Mail.Read`.
4. [Check the first poll](/fix/triggers#check-the-first-poll). Send a new email.

The editor adds `account` (type `outlook_mail`) and an optional input for each field of `outlook_mail.email_received` that a step reads.

| Field | Value |
| --- | --- |
| `message_id` | Graph message ID |
| `conversation_id` | Graph conversation ID |
| `sender` | Lowercase address from the From field, without the display name, or null |
| `subject` | Subject, or null |
| `snippet` | `bodyPreview` of Graph, the start of the body as text, or null |

Exchange addresses without `@` give a null sender. To select one sender, use the **YAML** tab.

```yaml
runs:
  onEvent:
    outlook_mail.email_received:
      when: "{{ event.sender == 'billing@example.com' }}"
```

## Watch a different folder

Replace the [Watcher file](/build/yaml/watcher) for the installation. Keep `emits.name` but choose a new watcher `name`. Its saved position refers to the original folder. Set the folder in `with`.

```yaml
call: outlook_mail.list_new_messages
with:
  folder: Archive
```

## When the watcher delivers mail

Druks polls every five minutes. The first successful poll saves a position. Messages received before this poll can be missed. Workflows using the same sign-in share the position.

Each later poll reads the [message delta](https://learn.microsoft.com/en-us/graph/api/message-delta) until it finds about 50 messages or reaches 40 seconds. Read flags and deletions do not start runs. Moving a message into the Inbox can trigger the workflow only if Graph received it recently. [Graph delays](https://learn.microsoft.com/en-us/graph/delta-query-overview#processing-delays) of about ten minutes or more can cause missed messages.

HTTP 410 or `syncStateNotFound` resets the position to now. Messages since the last poll can be lost. Other [poll failures](/build/yaml/poll), including a missing folder or HTTP 401, 403 or 429, preserve the saved position.
