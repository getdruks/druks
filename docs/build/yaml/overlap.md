---
title: "Keep runs from overlapping"
sidebarTitle: "Overlapping runs"
---

A workflow without a record has no row to limit it to one run. Two runs can then use the same browser login and the same data at once. Set `overlap` under `runs` to choose which starts Druks holds back.

**A scheduled workflow loses its waiting run at the next tick.** To keep a question open across ticks, such as a daily draft that someone approves days later, set `overlap: true`.

```yaml
runs:
  onSchedule: "0 8 * * *"
  overlap: true
```

| `overlap` | Starts that cannot overlap |
| --- | --- |
| Omitted | A schedule: the `onSchedule` cron or a Chat schedule |
| `true` | None |
| `false` | All, including **Run now**, on-demand starts, events and [`uses` calls](/build/yaml/uses) |

A Chat schedule with a list calls the workflow once for each item. Those calls are not held back, so each item gets its run.

Workflows on a record or a [personal sign-in](/build/yaml/sign-in-events) reject the key. A row or a sign-in already has one run of a workflow at a time.

## What a held-back start does

Druks checks the runs of the workflow across all accounts.

**A run is queued or running.** Nothing starts and nothing waits in a queue. The refusal links the earlier run.

| Start | Where you see the refusal |
| --- | --- |
| `onSchedule` cron | [Studio → Schedules](/use/schedules#check-the-last-run) shows **Skipped** and the link. Druks sends no message. |
| Chat schedule | Its chat |
| [Start route or tool](/build/yaml/workflow#start-on-demand) | A 422 response |
| `uses` call | The step fails its workflow |

**Runs only wait at a question.** Druks cancels each with the reason “A newer run replaced this run.” Then it starts. Druks refuses a later answer with that reason on the page, in Chat, Slack and Microsoft Teams and from a notification link. A question whose answer is already on its way counts as running.

A start that Druks refuses for another reason, such as an empty `needs` value or an unconfirmed Chat start, cancels nothing.

## Start a stopped run again

**Try again** and [Continue on the current file](/fix/runs#continue-on-the-current-file) are starts by a person, so only `overlap: false` holds them back. Druks then answers 409 while another run of the workflow is queued, running or waiting. The same applies to a called workflow that would start again. Neither button cancels another run.
