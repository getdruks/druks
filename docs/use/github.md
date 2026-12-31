---
title: "Ask for work on GitHub"
sidebarTitle: "GitHub comments"
---

**A mention can start work immediately.** The agent can answer, create a ticket, start a build or request a review. Replies appear as the App and are public on public repositories.

1. Open **Settings → Connections → GitHub** and select **Connect** beside **Your account**. Authorize the [GitHub App installed for Druks](/services/github).
2. In an issue or pull request where you have write access, tag the App. For example, `@druks-acme review this change`. An admin can find the tag in **Chat Settings → Channels**.
3. Read the reply in the inline thread or on the issue or pull request. Tag the App again for each follow-up or retry. Tags inside quotes do nothing. If you connect after commenting, send the tag again.

The agent reads the issue or pull request and up to 200 recent comments. Each author gets a separate conversation.

## GitHub identity

In your Chat sandbox, `git` and `gh` use your sign-in. Your permissions and the App’s permissions both apply. **Disconnect** revokes the grant.

The App bot authors sandbox commits when Druks can resolve its GitHub ID. New clones usually add you as co-author. A repository with its own hooks directory skips that line. If the ID lookup fails, Druks retries on the next turn. Software Factory builds use the App’s own credentials.
