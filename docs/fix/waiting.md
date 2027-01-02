---
title: "A run is waiting"
---

A `parked` run needs an answer. If the app names an approver, only that person can answer in Druks.

- [Phone call](/use/calls#answer-a-request-from-a-call) — open **Activity**.
- [Public WhatsApp number](/use/whatsapp) — unless someone else must approve, the number’s admin answers in **Message yourself**.
- Other questions — open **Inbox → Needs you** and [review the request](/use/approvals).

For a provider quota wait, [check the next attempt](/use/limits).

A waiting run keeps the version of the file that it started on. To ask again from a corrected file, [continue on the current file](/fix/runs#continue-on-the-current-file).

## No notification arrived

Check the conversation that started the run or the [notification destination](/use/notifications). A failed notification leaves the question open.

For Slack, verify the channel ID and invite the bot. On a self-hosted server, check the recorded delivery error in the notifications API.

## A decision expired

The default [deadline](/use/approvals) is 14 days. An app can set a different limit. A missed deadline normally fails the run with `gate_timeout`.

If no worker handles the expiry, the question stops accepting replies but can block another run for the same item. An hourly task cancels runs still waiting more than an hour after expiry. Look for “No worker continued this workflow after its question expired.” You can then start a new run.

## Software Factory is waiting for review

Check whether the pull request still needs review. If the review is complete, [check delivery](/fix/webhooks) and verify that the [GitHub App](/services/github) has a public webhook. Local Docker needs a [public listener](/operate/network) to receive GitHub events.

## Files disappeared after a provider limit

Check [what survives a wait](/use/limits#what-survives-a-wait). Search the [worker log](/operate/logs) for the stopped agent call ID.

- “Druks kept no files of agent call” can indicate more than 100 MiB of files outside the checkouts or a failure to read the old sandbox.
- “Druks could not put back the files of agent call” indicates a failure to restore files in the new sandbox. Read the reason that follows.
