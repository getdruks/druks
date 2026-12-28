---
title: "Share a sandbox across agent steps"
sidebarTitle: "Shared sandbox"
---

Use `sandbox: shared` to avoid starting a new sandbox and cloning the same repository for each agent step.

**Share only between trusted agents.** They can read and change each other’s files. They share a home directory, settings and credentials. Separate Git checkouts do not isolate secrets. Agent steps in these workflows have no browser tools.

Set `sandbox` on a workflow in an App file or at the top level of a Workflow file. For example, these steps can review the same repository using one clone.

```yaml
sandbox: shared
steps:
  - {name: review, instruction: review_code}
  - {name: verify, instruction: check_findings}
```

The first agent step opens the sandbox. Later agents can reuse it when their harness, repository, skills, secrets and sign-ins match. Other agents and each `run` step get separate sandboxes.

## Pass results between steps

Each agent starts in a clean folder. For a repository, `{{ workspace.repo_path }}` points to a detached checkout at the step’s pinned commit. Pass results through outputs. Do not rely on local edits surviving.

## Called workflows and pauses

The outermost workflow with `sandbox: shared` owns the sandbox. Its [called workflows](/build/yaml/uses), including parallel `forEach` runs, inherit it.

The owner releases the sandbox before an `ask` and when it ends. Active steps can finish using it. The next agent step after a pause opens a new one. If the sandbox is lost, affected agent steps restart together in a new sandbox. Retrying a called workflow on its own gives each agent step a separate sandbox.
