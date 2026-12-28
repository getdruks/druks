---
title: "Define a Workflow file"
sidebarTitle: "Workflow"
---

**Every account can use a standalone workflow.** Its runs, agent calls and artifacts are visible to everyone by default. For [events on a personal sign-in](/build/yaml/sign-in-events), only the owner can see that run.

To restrict a workflow to a team, put it in an [App file](/build/yaml/app) and [set team access](/operate/teams).

The YAML `name` identifies the workflow. Each instruction ID is `<workflow name>.<instruction name>`. Admins see all workflows in **Studio → Workflows**. Other users see those with `onDemand`.

## Start on demand

Set `runs.onDemand` to `true` to create a route and a tool. For `osv-scan-dependencies` use these names.

- `POST /api/workflows/osv-scan-dependencies/start`
- `start_osv_scan_dependencies`

Send the inputs as a JSON object. If all inputs are optional, you can omit the body. The API returns 202 with the run `id` and a `message`.

The tool uses the file description and input names. The workflow runs as the signed-in caller without a record. For workflows in App files, [use the app’s start route](/build/yaml/queries#start-a-workflow).

[First example](/build/first-workflow) · [Start rules](/build/yaml/triggers) · [Run with an agent](/build/yaml/agent)
