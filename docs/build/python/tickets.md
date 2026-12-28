---
title: "Ticket events"
---

Filter `ticket.*` events by tracker using `source`. Linear and GitHub support all four events below. Jira and Software Factory’s own board also publish `ticket.transitioned`.

```python
from druks.signals import subscribe

@subscribe("ticket.created", source="linear")
async def on_new_issue(*, identifier: str, **_: object) -> None:
    ...
```

| Event | Linear | GitHub |
| --- | --- | --- |
| `ticket.created` | someone creates an issue | someone opens an issue |
| `ticket.updated` | an issue's title, description, labels, or project changes | someone edits or reopens an issue |
| `ticket.commented` | someone comments on an issue | a comment on an issue, from any sender |
| `ticket.transitioned` | an issue's status changes | someone adds a label, through Software Factory's GitHub tracker |

## Shared fields

Each event includes
`source`, `ticket_id`, `identifier`, `title`, `url`, `project_name`, `labels`,
`team`, and `actor_id`. A field that the tracker sends no value for is `None`.
`identifier` is the ticket's name: `DRU-123` in Linear, `owner/repo#number` on
GitHub. It changes when a Linear issue moves to another team, or when someone
renames a GitHub repository. Store state under `ticket_id`, the tracker's own
id.

`actor_id` identifies the person who made the change. An event contains the updated ticket fields. Read the ticket for its description or
body. A Linear update that also changes the status publishes only
`ticket.transitioned`.

| Event | Adds |
| --- | --- |
| `ticket.created`, `ticket.updated` | nothing |
| `ticket.commented` | `comment_id`, `body`, `author`, `author_is_bot`, `author_can_write`, `parent_id` |
| `ticket.transitioned` | `status`, `assignee_id`, `assignee_email`, `assignee_name` |

A field that only one tracker gives is `None` in the events of the others. Filter
on `source` before you read it. `team` is the id of a Linear team.

`parent_id` is the comment that a Linear comment answers. A Linear comment names
no project or labels, so `ticket.commented` from Linear carries `None` for both.
A Linear comment on a project or a document publishes nothing.

On GitHub, `project_name` is the repository. A GitHub `ticket.commented` gives
`author`, `author_is_bot`, and `author_can_write`, as `github.pr_commented` has them.
