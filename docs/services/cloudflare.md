---
title: "Cloudflare"
---

## Connect Cloudflare

1. Install the `cloudflare` extra in the Druks runtime. [Enable the service](/connect/access) if its card is missing.
2. Use an account with a `workers.dev` subdomain. Create a token with Workers Admin access to exactly one account.
3. In **Settings → Connections → Cloudflare**, enter the token and select **Connect Cloudflare**.
4. Check that the card shows the intended account before you create resources.

The token gives Druks access to `api.cloudflare.com`. See [Cloudflare API tokens](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/).
