---
title: "Forgejo events"
---

1. In the repository, select **Settings → Webhooks**, then **Add webhook →
   Forgejo**.
2. In **Target URL**, enter:

   `https://<webhook-host>/_external/forgejo/events/`

3. Set **HTTP method** to `POST` and **POST content type** to
   `application/json`.
4. Generate a long random value for **Secret**.
5. In **Trigger on**, select **Push events**.
6. Select **Add webhook**.
7. Paste the secret in **Webhook secret** on the [Forgejo card](/services/forgejo).

Forgejo signs each [delivery](https://forgejo.org/docs/latest/user/webhooks/). Druks rejects missing or invalid `X-Forgejo-Signature` headers and ignores repeat `X-Forgejo-Delivery` IDs for 24 hours.

A branch push publishes `forgejo.repo_pushed`. Use `repo` for the full repository name, such as `acme/skills`. `to_default_branch` is true for a push to the default branch. Druks acknowledges other events without publishing them.
