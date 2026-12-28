---
title: "Zendesk · Watch new tickets"
---

Both tests require a [local installation](/start/local) or your own server. The [Cloud portal](/operate/install-files#on-druks-cloud) cannot install the app or restart Druks to load a workflow.

[Connect Zendesk](/services/zendesk) with a test account. The watcher sees [every ticket that account can read](https://developer.zendesk.com/api-reference/ticketing/tickets/tickets/#list-tickets). Limit access to sample tickets. Choose one test.

## Save tickets in the refund app

Start with [`refunds.yaml`](/build/first-app). On a shared server, [restrict the app to your team](/operate/teams). In the file, add `saves` under `Refund`, at the same level as `fields`. This replaces **Add refund** with automatic intake.

```yaml
    saves:
      onEvent:
        zendesk.ticket_created:
          fields:
            ticket: "{{ event.ticket_id }}"
            request: "{{ event.subject }}"
```

[Check](/build/check) and [load the file](/operate/install-files). [Check the first poll](/fix/triggers#check-the-first-poll), then create a ticket with the subject `Sam returned an unopened jacket after 10 days.`

After the next poll, open **Refunds**. Druks [saves the ticket](/build/yaml/save-event) and `onRecordAdd` starts the draft. This test uses the subject only. For the full request, use [`get_ticket` or `list_comments`](/clients/zendesk) before drafting.

## Classify tickets without an app

**Every account can open runs of this standalone workflow.** It does not create refund records.

1. In the [workflow editor](/build/editor), choose **Zendesk → A new ticket arrives**.
2. Select **Add a step → Agent**. In **Instructions**, enter `Classify this ticket as a refund or another request.` Under **Insert**, select **Subject**.
3. [Save and load the workflow](/operate/install-files). [Check the first poll](/fix/triggers#check-the-first-poll). Create a ticket with the subject `Refund for an unopened jacket`.
4. Open the latest run in **Studio → Workflows**. Look for a refund classification.

## Ticket fields

The workflow uses the installation’s connection. The editor adds an optional input for each field of `zendesk.ticket_created` that a step reads.

| Field | Value |
| --- | --- |
| `ticket_id` | Zendesk ticket ID, as text |
| `subject` | Subject of the ticket |
| `requester` | Zendesk user ID of the requester, as text |
| `priority` | `urgent`, `high`, `normal`, `low`, or null |
| `status` | Status of the ticket when the watcher read it, such as `new` or `open` |
| `url` | Page of the ticket for agents: `https://<subdomain>.zendesk.com/agent/tickets/<ticket_id>` |
| `created_at` | Time when Zendesk created the ticket, such as `2026-12-18T09:05:02Z` |

To start runs only for urgent tickets, use the **YAML** tab.

```yaml
runs:
  onEvent:
    zendesk.ticket_created:
      when: "{{ event.priority == 'urgent' }}"
```

## When the watcher delivers tickets

The built-in `zendesk-new-tickets` watcher polls every five minutes. The first poll saves the newest ticket ID and starts no runs. Later polls return up to 50 tickets with higher IDs, oldest first. After a pause, the watcher resumes from its saved position.

All support types count, including tickets handled only by AI. Later comments, status changes and tickets deleted before a poll do not trigger runs.

A poll checks the newest 1,000 tickets. A larger backlog can cause missed tickets. HTTP 401, 403, 429 and 5xx fail the poll without advancing its position.

[Check when a retry can repeat an event](/build/yaml/watcher).
