---
title: "Create or revoke a personal access token"
---

A personal access token lets a script or [assistant](/connect-your-agent) call Druks as you.

1. Open **Settings → API tokens**. Enter a **Token name** that identifies the client.
2. Select **mint**. Select **copy** and store the token securely before you select **done**. Druks shows it once.
3. For an API request, send `Authorization: Bearer <token>`. An invalid token returns HTTP 401 even if you are signed in through the browser.

## Revoke a token

If a token leaks, select **revoke** beside it and confirm. Access ends immediately. Create a replacement for the affected client.

The list shows each token’s prefix, expiry and last use. Druks updates last use hourly. Tokens expire after 365 days. Druks stores only a SHA-256 hash of the full token (`druks_pat_<prefix>_<secret>`).

Only a signed-in user can manage tokens. The token management API rejects requests with an `Authorization` header.
