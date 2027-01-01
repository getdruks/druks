---
title: "Allow a workflow to use a login"
sidebarTitle: "Browser in workflows"
---

An agent’s [browser step](/build/yaml/browser) asks before using your profile for the first time. A [Python app that borrows a browser directly](/build/python/browser) can use a ready profile without asking.

Only you can answer this question. Answer it signed in to Druks, or with the **Allow** button when a Slack or Teams chat shows the question. Druks refuses an answer sent with a [personal access token](/connect/tokens) or by an agent that works for you, such as your Chat agent. The agent sends you to the run instead.

1. Open the question in **Inbox → Needs you** or the run. Check the workflow and site.
2. Select **Allow** for a saved login. If the question links to a sign-in window, sign in and select **Save**.
3. Check the run. **The step starts again from the beginning.** The same workflow can use this profile on later runs. Each other workflow asks separately.

## Whose login does the agent use?

Druks checks [personal profiles first](/use/browser#create-a-profile). A ready shared profile needs no approval from the person running the workflow.

| Start | Personal profiles available |
| --- | --- |
| Manual start, including a workflow tool in Chat | The person who started it |
| Workflow scheduled in Chat | The person who set the schedule |
| Watcher on a personal sign-in | The sign-in owner |
| Webhook with a matching account | The person identified by the event |
| [Scheduled record](/build/yaml/schedules) | The account the record runs as |

Runs without a person use only shared profiles. These include bots, shared service watchers, cron schedules without a record and webhooks with no matching person. Retries and workflows started by another workflow keep the same access to personal profiles.

If a shared login expires during use, Druks alerts admins. The workflow does not wait for them to sign in.

A [scheduled Chat task](/use/schedules) has no interactive browser. Schedule a workflow with a browser step for sites that need a login.
