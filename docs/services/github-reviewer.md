---
title: "GitHub Reviewer"
---

## Connect a reviewer

GitHub prevents the [main GitHub App](/services/github) from approving its own pull requests.
By default, Software Factory posts reviews as comments. Connect a second App to approve or request changes.

In **Settings → Connections**, select **Connect** for GitHub Reviewer, then **Create it at GitHub Reviewer**. Install it on every repository that uses the main App. A failed review fails the build.

## Register the reviewer manually

1. In GitHub, open your account or organization settings. Select
   **Developer settings → GitHub Apps → New GitHub App**.
2. Enter a unique App name and your Druks homepage URL. Leave the callback URL
   empty and clear **Active** under **Webhook**. The reviewer needs no webhooks or user sign-ins.
3. Set these repository permissions: **Metadata: Read-only**,
   **Contents: Read-only**, and **Pull requests: Read and write**.
4. Create the App. On its settings page, record the **App ID** and select
   **Generate a private key**. Keep the downloaded PEM file.
5. Select **Install App**. Install it on every repository that has the main App.
6. For **GitHub Reviewer**, select **I already have an app**. Paste the
   App ID and the full PEM private key. Druks encrypts the private key before
   storage.

See GitHub's [App registration guide](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app)
for account and organization registration details.
