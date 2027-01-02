---
title: "Create a workflow in the editor"
sidebarTitle: "Workflow editor"
---

Only admins can save workflows. Druks uses a saved workflow at once, unless [a changed App file waits for a restart](/operate/install-files).

**Every account can use a standalone workflow.** [Personal sign-in runs](/build/yaml/sign-in-events) stay private. To limit shared data to a team and admins, [build an app](/build/first-app) and [restrict access](/operate/teams).

1. Open **Studio → Workflows → New workflow**. Choose an example or start with an empty workflow. Give it a unique [name](/build/yaml/names).
2. In **Steps**, select **Start → How it starts**. For a service event, select **When something happens in a service**. Choose the service and event.
3. Select **Add a step → Agent**. In **Instructions**, describe the task. Use **Insert** to add an input, such as a ticket subject.
4. To review the result, select **Add a step → Question**. Under **Shown with the question**, select the agent’s answer. [See who can answer](/build/yaml/approval#who-answers).
5. To correct a problem, select it. When the file is valid, select **Save**. If someone else changed it, reopen it first. After a change, live runs go on with the earlier version, and Druks says how many. To move a run that failed or waits, [continue it on the current file](/fix/runs#continue-on-the-current-file).
6. For an on-demand workflow, [run it](/use/workflows) with sample inputs. If a watcher supplies the event, [test the watcher](/fix/triggers#check-the-first-poll).

Use **YAML** for [other step operations](/build/yaml/steps). The editor treats each output of a [per-item workflow call](/build/yaml/uses) as a list.

For admins, **Studio → Map** shows which workflows use each step. Remove references before you delete a workflow.

You can also edit Step files. App, Service and Watcher files open read-only. [Copy a built-in watcher](/use/watchers) to customize it, or [install files](/operate/install-files) from the command line.
