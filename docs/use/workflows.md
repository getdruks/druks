---
title: "Run a workflow"
---

1. Open **Studio → Workflows**. Select an on-demand workflow. Check its description and steps.
2. Select **Start now**. If a form opens, enter the inputs or select **Use my last inputs**. If an option has disappeared, choose another one. If the form asks for a sign-in, follow the link to connect it.
3. Start the workflow. While it works, select **See how far it is** to see its progress.

Open a scheduled workflow to see its next three runs and its history. Check the [Inbox](/use/inbox) for questions and failures.

## Follow a run

For a workflow without a record, choose a start time under **History**. **Progress** lists the steps in file order, with outputs, repeated attempts and links to work they started. Expand a transcript to read the agent’s work.

**Skipped** means the step did not apply. **Not reached** means the run never got there. The steps are those of the file that the run started on. When Druks no longer keeps that version, it matches steps by name against the current file. A renamed step can then appear unreached.

[Stopping the workflow](/build/yaml/uses#stop-a-workflow) also stops unfinished workflows it is waiting for.

After a revision, repeated steps show the latest attempt. In Chat, one status message updates as work advances.

## Where results go

A workflow you start in Chat reports there. When a workflow with a [saved agent](/build/yaml/agent) and outputs starts outside Chat, Druks opens a conversation for the account that runs it. Ask the agent about the result there.

For a conversation Druks starts, look for a new thread at your [Slack notification destination](/use/notifications). When a [schedule for a Slack channel](/operate/slack#scheduled-reports) starts the workflow, the thread is in that channel. Without Slack, open **Inbox → Updates**, or select **Open the chat** on a workflow question. You can also use **Older chats** on the agent page. The chat of a run that a schedule started is linked from that run on the agent page. A new conversation appears in Chat’s list only after you write in it.

A workflow called by a [`uses` step](/build/yaml/uses) returns its results to the calling workflow.

[Start from Chat](/use/start-work) · [Edit a workflow](/build/editor)
