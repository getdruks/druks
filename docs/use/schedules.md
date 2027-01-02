---
title: "Schedule work"
---

## Schedule an agent task

1. In **Studio → Schedules**, select **New schedule**.
2. Choose an agent. Enter the task, time and days. For several items, paste one per line.
3. Choose **Report in**. Chat keeps the selected conversation. [Slack reports](/operate/slack#scheduled-reports) are visible to everyone in the channel.
4. Save. Check the timezone and **Next run**.

Or ask in Chat. Specify the task, days and time, then confirm.

## Schedule work that needs a browser

A scheduled Chat task can read public pages. To sign in or click buttons, use an installed [workflow with a browser step](/build/yaml/browser).

- **Your login** — ask Chat to run the workflow by name at a set time. Confirm the schedule and [allow access](/use/workflow-browser) when prompted.
- **Shared login** — an admin can set a [workflow timer](/build/yaml/schedules). A timer without a record can use only shared profiles.

## Manage a schedule

| Schedule | Who can change it |
| --- | --- |
| Workflow timer | An admin, in the installation timezone |
| Your Chat schedule or [reminder](/use/reminders) | You, in your account timezone |

In **Studio → Schedules**, open the schedule. Change the time and select **Save changes**, or select **Pause** or **Resume**.

Recurring schedules skip missed starts after downtime. [One-time starts on records](/build/yaml/schedules) can catch up.

**Check the row count before selecting Run now.** It can start one run per eligible row. The next scheduled time stays the same.

## Check the last run

Times in the schedule window use the timezone shown there.

- **Agent task** — **Last run** shows the newest item result. If any item’s latest run failed, the schedule shows **Failed**. Check **Report in** if the task succeeded without a message. On the agent page, each run links to its chat, and to its Slack thread when it has one.
- **Workflow timer** — **Last run** shows the scheduler’s latest attempt. Open the runs it started to check the work itself. **Skipped** means [an earlier run had not finished](/build/yaml/overlap). Follow the link to that run.
