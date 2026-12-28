---
title: "Deliver status updates"
---

[Report progress](/build/python/progress) to keep one status message up to date. A report replaces the previous status.

## Where the status appears

Druks can [open a chat for a workflow](/use/workflows#where-results-go) even if an event or schedule started it.

| Workflow conversation | Status |
| --- | --- |
| Slack | In the original thread or direct message |
| Web Chat | In the conversation. Chat refreshes it every two seconds and keeps it after the run ends. |
| A chat without status messages, such as WhatsApp or Teams | Druks keeps the status without sending a separate notification. |
| No chat | The account’s [Slack notification channel](/use/notifications), or a direct message if the account has linked Slack. |

If there is no Slack destination, Druks keeps the status without posting it.
A web run without a report shows an activity line while it runs.

## What changes during a run

| State | What Druks displays |
| --- | --- |
| Running | The latest report |
| Waiting | A notice with the question label if available. Active steps show “waiting”. |
| Resumed | The original report without the waiting notice |
| Finished, failed or canceled | A final notice and the outcome on steps that were still active. Completed steps keep their status. |
| Retried | The same message with the last report until the next update |

The workflow reports its outcome to its chat. Druks also notifies the account if a workflow fails without a chat or in a web chat that Druks opened for it.

## Slack delivery

Slack uses the same [block limits](/build/channels/slack) as approvals. Status buttons open links. With `urls.endpoint` set, **Open in Druks** opens the run. A [single card](/build/channels/slack-layout) includes the notice if it fits.

Druks normally sends an edit one second after the last change. During continuous updates it sends the latest version about every five seconds.
A delivery failure triggers retries without failing the workflow. If retries run out, the next report sends the latest status.

An approval usually appears as a separate reply that mentions the person who must answer. In an existing chat thread, both messages stay in that thread.
Druks sends a separate question if the status has no message, the approver did not receive it, the account lacks a linked Slack user or Slack rejects the reply.
Answering or closing a question edits only that question.
