---
title: "Start work from Chat"
---

**Check who can see the run.** Even from a private chat, a [standalone workflow](/build/yaml/workflow) normally shares runs and files with everyone.

Review the workflows and inputs. Only you can confirm. **Start** accepts all proposals. **Not now** declines.

You can also reply `yes` or `start` immediately. In WhatsApp, use `yes`. An intervening message cancels the proposal.

## Direct commands

**These commands start work immediately.** Type `!` followed by the name of an installed workflow and its required inputs in order. Put a value with a space or an apostrophe in double quotes.

- Workflow file — `!release-druks-app acme/web`
- App file — `!vendor_review.shortlist acme`
- Python app — `!software_factory.review acme/api 12`

For a workflow that works on a row, name the row first. Use its title or key. Capitals do not matter. If it has neither, holds a sign-in, or shares its name with another row, use the number at the end of the row page’s address.

Druks links to the run or shows how to correct the inputs. Unknown or inaccessible commands go to the agent as text.

A [GitHub mention](/use/github), [phone call](/use/calls) or public bot can also start work without confirmation.

## Tasks without a saved workflow

Describe the task. Chat can start `chat.run_task` in a fresh sandbox. Open the run for cost and Chat for the result or error. [Scheduled tasks](/use/schedules) can finish without a message.

[Agent access](/use/agent-access) applies to tasks and schedules. Without a saved agent, Druks uses the `chat.run_task` model and all enabled skills. Only the owner can open tasks from private agents or previews.
