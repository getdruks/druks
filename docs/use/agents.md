---
title: "Create or edit an agent"
---

In **Studio → Agents**, search by name or description. Agents without an owner appear only under **All**. Expand a row to see the agents under it.

[Start from a job description](/start/first-run#describe-the-job) or fill in the form yourself.

1. Select **New agent**. On **Agent**, enter a name, description and instructions. Review any edits from **Improve with AI**.
2. Choose **Only you** or **Everyone**, then a model. Check [who pays](/use/agent-access).
3. Leave **Effort** at the [installation default](/operate/models) to follow future changes. A level you choose here applies to chats, tasks, schedules and workflow steps.
4. On **Skills and services**, choose what the agent can use. Each service shows your own connection.
5. [Try the draft](/use/preview). Select **Create agent** and then **Chat now**.

Admins can [add Slack, WhatsApp or phone access](/use/agent-channels) on **Channels**.

In workflow files, use the agent’s original slug. For example, `Release manager` becomes `release-manager`. Renaming the agent keeps that slug. The **Workflows** list includes workflows that name this agent. A workflow that [selects an agent](/build/yaml/agent) from an input or field appears after it uses this agent.

## Group agents

Under **Who it is**, set **Shown under** to a top-level **Everyone** agent you can edit. This changes only the list. Choose **No one** to restore a separate row.

## Change or copy an agent

You own agents you create here. You and admins with access can edit or delete them. An admin can transfer ownership. For public agents, **No owner** limits edits and deletion to admins.

**Save changes** applies edits on the next turn. For an [Agent file](/build/agent-file#edit-or-remove-the-file), it also updates the file on the server. All tabs share one draft. It survives a reload and keeps your edits when someone else saves. Druks sends only the fields you change.

**Duplicate** creates a private draft with the same description, instructions, skills, services, model and effort. Choose a new name. The picture and channels stay with the original.

To apply a correction across chats and workflows, [review the agent’s lessons](/use/lessons).

## Delete an agent

**You cannot undo this.** Deleting an agent also removes its Agent file, if it has one. Check the counts in the delete dialog. Use **Duplicate first** to keep a private copy.

**Delete agent** stops active and queued work, chats, reminders and schedules. Messages and files become unavailable. Runs remain in Activity. Druks releases the name, slug, Slack channel and numbers.
