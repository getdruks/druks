---
title: "Google · Watch Gmail"
---

Use [local Druks](/start/local) or your own server. New workflows [require a restart](/operate/install-files#on-druks-cloud).

**New mail can trigger a run even if a filter archives it.** Druks excludes mail in Sent, Drafts, Spam or Trash unless it is also in the Inbox. A message to yourself can trigger a run. Moving an old message does not.

1. As an admin, enable the [Gmail API](https://developers.google.com/workspace/gmail/api/reference/rest) and [connect Gmail](/services/google).
2. In the [workflow editor](/build/editor), choose **Gmail → A new email arrives**. Add a **Question**. Under **Shown with the question**, select **Subject**. [Save and load](/operate/install-files).
3. As the mailbox owner, sign in under **Settings → Connections → Gmail**. Allow the workflow. Reconnect if `gmail.read` (`gmail.readonly`) is missing.
4. Have the admin [check the first poll](/fix/triggers#check-the-first-poll). Email the connected mailbox with the subject `Invoice test`. Check that Gmail received it.
5. As the owner, find `Invoice test` in **Inbox → Needs you** and select **Continue**. Only you can open [this run](/build/yaml/sign-in-events).

The editor adds `account` (type `gmail`) and optional inputs for the `gmail.email_received` fields your steps use.

| Field | Value |
| --- | --- |
| `message_id` | Gmail message ID |
| `thread_id` | Gmail thread ID |
| `sender` | Lowercase From address without display name, or null |
| `subject` | The whole Subject header, or null |
| `snippet` | Plain text with HTML entities decoded once, or null |

In YAML, use `markdown` for long subjects and `message_id` to [read the body](/recipes/google-read-an-email). To filter by sender, open the **YAML** tab.

```yaml
runs:
  onEvent:
    gmail.email_received:
      when: "{{ event.sender == 'billing@example.com' }}"
```

## Watch only the Inbox

**This affects every subscriber.** As an admin, open **Studio → Watchers → Gmail new emails**. Select **Open the file**, then **Copy**. Keep the name and event. Add this line at the end.

```yaml
with: {label: INBOX}
```

[Save and restart Druks](/operate/install-files). The copy keeps the saved position. To restore the original watcher, [remove the copy](/operate/install-files#read-remove-or-restore-files) and restart.

## Watch one label

To include older mail when labeled, install this [Watcher file](/build/yaml/watcher) on the server. The editor cannot save Python polls. Both watchers run. Select `acme.billing_mail` in your workflow.

```yaml
apiVersion: druks/v1
kind: Watcher
name: acme-billing-mail
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme.billing_mail
  label: A Gmail message gets the Billing label
  fields: [message_id, thread_id, sender, subject, snippet]
run: |
  async def poll(gmail, position, label):
      label_id = await gmail.get_label_id(label)
      position, changes = await gmail.list_changes(position, kind="labelAdded", label=label)
      # Gmail also reports other labels added to the same message.
      ids = [change["message"]["id"] for change in changes if label_id in change["labelIds"]]
      mails = [
          await gmail.get_message(message_id, has_body=False)
          for message_id in dict.fromkeys(ids)
      ]
      return position, [mail for mail in mails if mail]
with:
  label: Billing
```

Use a label name or ID. Starring a message already labeled **Billing** does not trigger a run.

## When the watcher delivers mail

`gmail-new-emails` polls every five minutes while a subscriber has permission. The first successful poll saves the starting position. Messages received before it do not start runs.

Subscribers on one sign-in share that position. Each poll reads about 50 changes, including the last full history record. Disabled workflows miss events while others run.

When all subscribers stop, Druks can catch up until Gmail history expires, typically after a week. Druks then keeps messages already read and skips the gap. A revoked sign-in stops polling until the owner reconnects.

[Poll failures](/build/yaml/poll) · [When a retry can repeat an event](/build/yaml/watcher)
