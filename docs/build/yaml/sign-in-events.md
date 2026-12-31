---
title: "Start from a personal sign-in"
---

For a personal watcher event, only the sign-in owner can see the run. This applies to standalone Workflow files and to app workflows without a record. Give one input the type of the watched service. Only a watcher event for that service can start the workflow.

This App file shows the email subject to the mailbox owner for review.

```yaml
apiVersion: druks/v1
kind: App
name: mail_review
workflows:
  - name: review
    inputs:
      - {name: account, type: gmail}
      - {name: subject, type: markdown, optional: true}
    runs:
      onEvent:
        gmail.email_received: {}
    steps:
      - {name: review_subject, ask: [subject]}
```

Druks sets `account` to the Gmail sign-in that received the message. Other inputs come from event fields with matching names or from templates in the event’s `inputs` mapping.

For a service that also accepts a shared key, the input determines which events start the workflow. Personal events skip workflows without the service input. Shared events skip workflows that require it.

## Order runs

The watcher’s `emits.key` identifies an item and `emits.title` gives its display text. Here, runs for the same message wait for each other. Other messages can proceed. Druks creates no app record for the message.

To process a whole thread in order, use its ID as the event’s `subject`. Replace the `runs` block with this one.

```yaml
    runs:
      onEvent:
        gmail.email_received:
          subject: "{{ event.thread_id }}"
```

Without a watcher key or workflow subject, runs wait for earlier runs of this workflow on the same sign-in.

## Allow access

In **Settings → Connections**, open the service. On your sign-in, allow the app or standalone Workflow file. New sign-ins start with no apps selected. The watcher polls while at least one selected app or workflow uses the event.

A step that needs the service must declare [`access`](/build/yaml/access). If an app also [saves events to records](/build/yaml/save-event), the checkbox warns that the saved items are shared with other app users.
