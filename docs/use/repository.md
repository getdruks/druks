---
title: "Set review and merge policy"
sidebarTitle: "Repository rules"
---

Set `on_approval` in `.druks/software_factory/config.yml` to choose what happens after a reviewer approves the pull request.

| Value | Behavior |
| --- | --- |
| `none` | Default. Druks marks the pull request ready for review and ends the build. The repository's own process merges it. Druks records the merge when GitHub announces it. |
| `merge` | Druks squash-merges the pull request, or enables auto-merge when checks still run. |

## Before a merge

After each implementation round, the build waits for CI on the current commit. Failing checks return the change to the implementer. With Claude Code, the agent continues its conversation for that build. Other CLIs start a conversation per round.

The pull request leaves draft when the review finds no changes after CI passes, or when a person approves it. If the pull request stays in draft after the last round, a person must act even with `gates.implementation_approval: none`.

When GitHub refuses a merge and auto-merge because the branch is behind, Druks updates it. If the head changes within a minute, it waits for fresh checks and retries. A remaining refusal pauses the build. Resolve the cause on GitHub, then approve or merge manually.

## Apply a policy change

Push `config.yml` to the default branch. If a team restricts Software Factory, the author needs app access. Druks ignores unauthorized pushes, including merges by the operator App. Check the next build for the new settings.

Keep implementation and review rules in `.druks/software_factory/review.md`. The rules override conflicting prompt instructions. Use a heading such as `## frontend/**` for path-specific rules.

[Use a larger test machine](/use/rig) · [Connect a reviewer](/services/github-reviewer)
