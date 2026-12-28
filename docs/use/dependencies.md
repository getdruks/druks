---
title: "Build tickets in dependency order"
---

Set the ticket to its [trigger status](/use/trackers). Druks normally waits for each blocking ticket to finish.

| Tracker | Blocker | Finished when |
| --- | --- | --- |
| Linear | Blocked by | Completed or canceled |
| GitHub | Issue dependency visible to the installation | Closed or labeled done |
| Jira | Blocks link | Status category is Done |
| Druks board | Blocked by | Done |

A private dependency outside the GitHub installation cannot hold a build. On the Druks board, removing the last open blocker also releases the ticket. A board build uses the assignee’s account. See [build accounts](/use/assignment) for other trackers. Leaving the trigger status cancels waiting work.

## Build on an open pull request

**Keep `gates.implementation_approval` set to `human`.** A dependent build can use unapproved code. The blocker must have a non-draft pull request, be the only open blocker and be the only blocker with work in the same repository. Cross-repository blockers must finish first.

Druks targets the blocker’s branch until it merges. Include `agent/**` in GitHub branch filters to run checks before that merge.

| Change to the blocker | Effect on dependent work |
| --- | --- |
| Branch changes | Druks reapplies the changes, keeps the last commit message and force-pushes one commit. Checks run again without a second agent review. |
| Merge | Druks moves the base to the default branch and updates dependent branches as needed. |
| Conflict | The build stops and leaves the branch intact. |
| Closed without merge | Dependent builds stop. |

With `on_approval: merge`, Druks waits for the blocker and fresh checks. If GitHub refuses a merge with failing checks, work returns to the implementer. Change requests go to triage.

## Split work on Linear

A person must approve the planner’s split. Druks creates linked sub-issues per repository at the resting status. The parent returns to the resting status without a pull request. A new split reuses existing tickets and adds missing links. Cancel obsolete blockers yourself.
