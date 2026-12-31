---
title: "How a refund app works"
sidebarTitle: "Example app"
hideFooterPagination: true
---

A developer can build a queue on your server where a support lead reviews each refund reply before the customer gets it.

## What your team sees

| Ticket | Next action |
| --- | --- |
| 1042 · Sam returned an unopened jacket after 10 days | Review the draft |
| 1043 · Jo omitted the return date | Ask for the date |
| 1044 · Lee’s return was approved | See the sent reply |

## What happens to Sam’s ticket

1. The **app** [saves each Zendesk ticket](/recipes/zendesk-watch-new-tickets) as a refund record. Each new record starts a separate run of the **workflow**.
2. An **agent** reads the request and the policy in Confluence, then drafts a reply.
3. The app assigns the review to the support lead and [notifies them in Slack](/use/notifications). Only the lead can approve the reply or request changes.
4. The app [sends the approved text to Zendesk](/clients/zendesk). The **run** shows the steps, decision, result and cost.

After a restart, Druks reuses [completed steps](/build/recovery). An interrupted send can repeat. Check the ticket before you retry.

## Try it yourself

- [Build the queue in YAML](/build/first-app) on your computer or server. Enter a ticket and request changes. The sample uses a fixed policy. Anyone with app access can approve. Nothing is sent.
- [Choose one reviewer with Python](/build/yaml/python). Start each review through the API. A developer must automate that step and add revisions and delivery.
