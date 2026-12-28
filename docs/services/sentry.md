---
title: "Sentry"
---

## Connect an internal integration

An owner or a manager of the organization creates the
[internal integration](https://docs.sentry.io/organization/integrations/integration-platform/internal-integration/)
in Sentry. Sentry installs it on the organization.

1. In Sentry, open **Settings → Custom Integrations**, and create an internal
   integration.
2. Under **Permissions**, give it the permissions that your apps and the
   watcher need:
   - **Read** on **Organization** for `list_projects`, `list_new_issues`, the
     [watcher](/recipes/sentry-watch-new-issues), and the check of
     the card
   - **Read** on **Issue & Event** for `list_issues`, `list_new_issues`,
     `get_issue`, `get_event`, and the watcher
   - **Read & Write** on **Issue & Event** for `update_issue` too
3. Save the integration. Copy its token, and paste it as the API key on the
   Sentry card in **Settings → Connections**. The token does not
   expire.

A project DSN can send events but cannot read issues.

Druks checks the token with
[`GET /api/0/organizations/`](https://docs.sentry.io/api/organizations/list-your-organizations/),
and the card shows the slug of each organization that the token reaches.

## Access

The integration’s [scopes](https://docs.sentry.io/api/permissions/) apply to every project in the organization.
**Organization** read grants `org:read`. **Issue & Event** read grants `event:read`. Write adds `event:write`.
A personal token can reach all organizations accessible to its creator.

Druks uses only `sentry.io`. The proxy cannot supply the token to [regional endpoints](https://docs.sentry.io/organization/data-storage-location/) or self-hosted Sentry servers.

[Sentry — Watch new issues](/recipes/sentry-watch-new-issues) · [Sentry client](/clients/sentry)
