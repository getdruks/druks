---
title: "PostHog"
---

## Connect a personal API key

Use a personal API key. The project token for event collection returns HTTP 401.

1. Open the
   [Personal API keys](https://us.posthog.com/settings/user-api-keys) section
   of your account settings, and click **+ Create a personal API Key**. On EU
   Cloud, open the same page on `eu.posthog.com`.
2. Give the key a label, such as `Druks`. Limit the key to the project that
   your apps read, and give it only the scopes `project:read`, `insight:read`
   and `query:read`. See
   [Personal API keys](https://posthog.com/docs/api/personal-api-keys) and
   [API scopes](https://posthog.com/docs/api/scopes).
3. Copy the key. PostHog shows it only once.
4. Find the API host and the project ID in the address of the project in your
   browser. In `https://us.posthog.com/project/12345/insights`, the API host is
   `us.posthog.com` and the project ID is `12345`. See
   [Finding your IDs](https://posthog.com/docs/api/state-dependent-requests#finding-your-ids).
5. Paste the API host, the project ID, and the key as the API key on the
   PostHog card in **Settings → Connections**.

For a self-hosted project, enter only the hostname. Omit the scheme, path and port.
Druks checks the project with `GET /api/projects/<project ID>/`. Verify the ID and name on the service page.
For HTTP 403, check the project and `project:read` scope. If you rotate the key, replace it on the card.

## Access

The scopes above let the app read project settings and insights and run queries. They grant no write access.

[PostHog client](/clients/posthog)
