---
title: "Register a GitHub App manually"
sidebarTitle: "GitHub manual registration"
---

Open **Developer settings → GitHub Apps → New GitHub App** in GitHub.
Use the Druks [public addresses](/operate/network).

| Field | Value |
| --- | --- |
| Webhook URL | `https://<webhook-host>/_external/github/events/` |
| Webhook secret | A random secret. Save it for the Druks card. |
| Callback URL | `https://<dashboard-host>/api/oauth/callback` |

Subscribe to check run, check suite, issue comment, issues, pull request, pull request review, pull request review comment, push, repository, status and workflow run events. Keep **Expire user authorization tokens** on. Druks requires the refresh token.

| Repository permission | Access |
| --- | --- |
| Metadata | Read |
| Contents | Read and write |
| Pull requests | Read and write |
| Issues | Read and write |
| Checks | Read and write |
| Commit statuses | Read and write |
| Workflows | Read and write |
| Actions | Read and write |
| Repository creation | Write |
| Administration | Read |
| Discussions | Read |
| Dependabot alerts | Read |
| Code scanning alerts | Read |

| Organization permission | Access |
| --- | --- |
| Members | Read |

| Account permission | Access |
| --- | --- |
| Email addresses | Read |

After registration, open the GitHub App’s **General** settings. Copy the App ID and client ID. Generate and save a client secret and [download a private key](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps) in PEM format.

Install the App only on repositories Druks needs. [Connect the App in Druks](/services/github#use-existing-credentials).

To change access, open **Permissions & events**. Each account that installed the App must accept the change. Run `druks doctor` to check for missing permissions.
