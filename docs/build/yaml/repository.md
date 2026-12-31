---
title: "Run in a repository"
---

A workflow can read the same Git commit across steps and retries. In this App file fragment, the `Site` record supplies the repository.

```yaml
records:
  - name: Site
    fields:
      - {name: repo, type: repository, key: true}
      - {name: summary, type: markdown}
workflows:
  - name: sum_up
    record: Site
    runs:
      onDemand: true
    steps:
      - {name: count, run: 'echo "{\"commits\": $(git rev-list --count HEAD)}"', outputs: [{name: commits, type: number}]}
      - {name: write, instruction: write}
instructions:
  - name: write
    prompt: "Read the code in {{ workspace.repo_path }} and write a summary."
    outputs: [{name: summary}]
```

## Select the repository

Druks reads the record’s `repository` field after applying the workflow inputs. If the record has no such field, Druks looks for a single `repository` input on the workflow. An empty value, a list, a field on a linked row or a Step file input gives no checkout. The working directory then starts empty.

## Keep the same commit

At startup, Druks reads the latest commit on the default branch from GitHub. It saves the repository and commit in a [checkpoint](/build/recovery), even when no step needs a sandbox. Replays, retries and approvals keep that commit. If a step changes the repository field, the next run sees the new value.

A [schedule with `skipUnchanged`](/build/yaml/schedules) can skip rows with no new commits.

## Share results between steps

By default, each script or instruction gets a fresh sandbox with a full clone at the saved commit. Agent steps can [share a sandbox and clone](/build/yaml/shared-sandbox). Shared Step files use the caller’s repository. Scripts run in the checkout. Prompts read `{{ workspace.repo_path }}`, which is empty without a repository.

Pass results through outputs. Each step starts with a clean checkout. Steps with only `value` outputs and steps with `ask` need no sandbox.

## GitHub access

A checkout uses a **read-only** token for that repository. To push, give the step `access: [github.write]`. The [GitHub App](/services/github) must have the necessary permissions.

```yaml
steps:
  - name: publish
    needs: [repo]
    access: [github.write]
    run: ./publish-branch
```

By default, the step acts as the App. It can clone an uncovered public repository without a token. If it asks for write access there, it fails before the sandbox starts.

To use a person’s [GitHub sign-in](/services/github#link-a-personal-github-account), supply it through the record key, an input or a [step actor](/build/yaml/as-user). Select `github.read` or `github.write` in `access`. A Step file without a `github` input uses the caller’s App token. Instruction commits use the App’s bot identity and credit the signed-in person as co-author.

**A saved agent can have separate GitHub access.** Its GitHub MCP server uses the person’s full sign-in. If the step has no GitHub token, the agent can also supply that sign-in to the sandbox. Use [`services: []`](/build/yaml/agent#restrict-services-for-one-step) to exclude both grants from the agent.
