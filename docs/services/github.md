---
title: "GitHub"
---

## Install the GitHub App

Ask a Druks admin to open **Settings → Connections → GitHub**. On Cloud, the portal cannot enable a [missing card](/connect/access).

- **Connect** — review the [repository permissions](/services/github-permissions) and choose only the repositories you need.
- **Already installed** — check the repository in **Software Factory → Projects**.
- **Self-hosted server** — [create an App](#create-an-app-on-a-self-hosted-server) or [connect an existing App](#use-existing-credentials).

## Create an App on a self-hosted server

**Set the [public address](/operate/network) first.** Set `urls.endpoint` to the dashboard URL. For a separate HTTPS listener, set `urls.webhook_host`. On loopback, use an HTTPS tunnel. Without HTTPS, Druks creates the App without event subscriptions.

1. As a Druks admin, select **Connect** for GitHub, then **Create it at GitHub**.
2. Enter the GitHub organization, or leave the field empty for a personal account.
3. Accept the request on GitHub. Druks stores the credentials and opens the installation page.
4. Install the App on the repositories you need. Check access in **Software Factory → Projects**.

If you created the App without a webhook, configure the public address and create it again.

## Use existing credentials

**Changing the client ID revokes all linked accounts.** Leave a secret blank to keep its stored value.

Select **Connect**, then **I already have an app**. Enter the App ID, client ID, client secret, original PEM private key and webhook secret if the App uses webhooks. Druks checks the ID and key, then saves the App slug.

## Link a personal GitHub account

To [request work in GitHub comments](/use/github) or use GitHub commands in Chat, select **Connect** beside **Your account**.
Your GitHub identity links to your existing Druks account. Tag the App by its slug, such as `@druks-acme`.

[Control GitHub access in a workflow](/build/yaml/access#github-permissions) or a [Python workspace](/build/python/workspace).

[Manual registration](/services/github-permissions) · [Review identity](/services/github-reviewer) · [Events](/events/github) · [First build](/use/software-factory)

[Post a check](/recipes/github-post-a-check) · [Run GitHub Actions](/recipes/github-run-actions)
