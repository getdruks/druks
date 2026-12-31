---
title: "GitHub events"
---

[Install the GitHub App](/services/github) with webhooks enabled. For a YAML workflow, check the [event filters](/build/yaml/events) for forks, bots and authors without write access.

## Pull requests

`github.pr_opened`, `github.pr_synchronized`, `github.pr_edited`, `github.pr_ready_for_review` and `github.pr_review_requested` include the App’s own pull requests.

Each has `repo`, `pr_number`, `branch`, `is_fork`, `base_branch`, `head_sha`, `title`, `body`, `draft`, `author` and `author_can_write`. When a Python subscriber matches a branch name, filter with `is_fork=False`. A fork can reuse that name.

The lists `requested_reviewers` and `requested_reviewer_ids` contain logins and numeric IDs in GitHub order. Both are empty when nobody is requested. [Start a workflow for each reviewer](/build/yaml/events#choose-who-runs-the-workflow).

`github.pr_review_requested` also gives `requested_reviewer` and `requested_reviewer_id` for the newly requested person. Both are null for a team.

`github.pr_closed` carries `repo`, `pr_number`, `branch`, `merged` and `resolved_at`.

## Comments and reviews

- `github.pr_commented` includes `repo`, `pr_number`, `comment_id`, `body`, `author`, `author_is_bot`, `author_can_write`, `actor_id` and `review_thread_id`. The last field identifies the first comment in a review thread. It is null outside a review thread.
- `github.pr_review_submitted` has `repo`, `pr_number`, `branch`, `action`, `reviewer`, `author_is_bot`, `author_can_write`, `body` and `is_latest_commit`. Only `approve` and `request_changes` publish this event.
- `github.pr_review_dismissed` includes `repo`, `pr_number`, `branch`, `reviewer`, `dismissed_by` and `is_latest_commit`. For both review events, `is_latest_commit` identifies a review on the current head commit.

For comments and submitted reviews, use `author_is_bot=False` in Python to select people only.

## Issues and pushes

- Issue comments publish [`ticket.commented`](/build/python/tickets). [GitHub Chat](/use/github) can answer mentions on issues and pull requests.
- `github.issue_labeled` includes `repo`, `number`, `issue_id`, `label`, `actor_id`, `title`, `url`, `assignee` and `assignee_id`.
- `github.repo_pushed` includes `repo`, `to_default_branch` and `paths`. The paths come from the commits GitHub sent. A force push can omit changes.

## Checks and statuses

Each event includes `repo`, `head_sha` and `branches`. The list can be empty for a fork or tag.

| Event | Extra fields |
| --- | --- |
| `github.check_suite_completed` | None |
| `github.check_run_completed` | `check_name` and GitHub’s `conclusion`, including for the App’s own checks |
| `github.commit_status_updated` | `state` and `is_pending`, true while the state is `pending` |

[Post a check](/recipes/github-post-a-check) · [Start GitHub Actions](/recipes/github-run-actions)
