---
title: "Which account starts a build?"
---

Software Factory uses the tracker to select the Druks account for a build.

| Tracker | How Druks identifies the person |
| --- | --- |
| Linear | Webhook actor and Linear sign-in |
| Jira | `x-jira-initiator` and the [provider account](/connect/grants) of a personal MCP connection |
| GitHub | Person who applied the label and their [GitHub sign-in](/services/github) |
| Druks board | Ticket assignee |

A shared connection or multiple matches cannot identify the person. The operator App’s own label has no personal account.

If a [team](/operate/teams) restricts Software Factory, the person must have a matching account with app access. Druks acknowledges the delivery and logs the refusal. With no team restriction, an unmatched person falls back to the assignee, then the default account. A delivery without a person also tries those accounts in order.
