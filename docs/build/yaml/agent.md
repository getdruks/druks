---
title: "Run a workflow with a saved agent"
---

[Create an agent](/use/agents) with **Everyone** access or [define one in Markdown](/build/agent-file). Set `agent` in an App or Workflow file to the slug on the agent’s page. Renaming the agent keeps its slug.

```yaml
workflows:
  - name: cut_release
    record: Release
    agent: release-manager
    steps:
      - {name: draft, instruction: draft_notes}
      - {name: publish, uses: publish-release-notes}
```

For `instruction` steps and Step files with a `prompt`, Druks uses the saved agent’s name, description, instructions, [lessons](/use/lessons), harness, model, effort and skills. Omit `skills` from these instructions and Step files. [Check who pays](/use/agent-access).

## Let the caller choose

Use an `agent` input to select one public agent when the workflow starts. This Workflow file drafts a review of supplied text.

```yaml
apiVersion: druks/v1
kind: Workflow
name: review-draft
agent: "{{ workflow.reviewer }}"
runs:
  onDemand: true
inputs:
  - {name: reviewer, type: agent}
  - {name: draft, type: text}
instructions:
  - name: review
    prompt: "Suggest one change to this draft. {{ workflow.draft }}"
    outputs:
      - {name: suggestion, type: text}
steps:
  - {name: suggest, instruction: review, services: []}
outputs:
  - name: suggestion
```

In an App file, `agent: "{{ record.coordinator }}"` reads an `agent` field on the workflow’s record. Use a single value without filters or other text. To ask several agents, [call a workflow for each one](/build/yaml/uses).

An empty input or field, a deleted agent or a private agent fails the run before the first sandbox starts. A retry keeps the original agent. A called workflow chooses its own agent.

With outputs, a saved agent can [report results in a new conversation](/use/workflows#where-results-go).

[`druks check manifest --step`](/build/test-step) previews the prompt without the saved agent’s name, description, instructions or lessons.

## Restrict services for one step

By default, the agent gets MCP servers and the run account’s sign-ins for its configured services. Untrusted text in a web page or email can try to control the agent. Use `services` on an agent step to limit access. Use `[]` to remove all services inherited from the agent.

```yaml
    steps:
      - {name: read, instruction: read_feedback, services: []}
      - {name: draft, instruction: draft_notes, services: [github]}
```

Use service slugs or MCP server names from the agent’s list. An unknown entry fails the step before the sandbox starts. This limit leaves [browser access](/build/yaml/browser) and explicit `access` or `secrets` grants unchanged.

Without a saved agent, steps inherit no service MCP servers.
