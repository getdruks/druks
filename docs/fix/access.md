---
title: "I cannot open the dashboard"
---

- **Druks Cloud.** [Sign in and open your cloud](/start/cloud) with the email address on the invitation. If your business is missing, ask the owner to check [cloud membership](/operate/teams).
- **Local Docker.** Open [http://127.0.0.1:8001](http://127.0.0.1:8001) on the machine where you installed Druks. If it does not respond, [check the stack](/fix/startup). Keep this unauthenticated dashboard private.
- **Your organization’s server.** Use the dashboard URL your administrator provided. If the browser redirects to a sign-in page, sign in with your work account.

Once the dashboard opens, you can [create your first agent](/start/first-run). If an app is missing, check [app permissions](/operate/teams).

## For self-hosted administrators

[Check the identity proxy](/operate/identity) and the configured mode.

```bash
cd ~/druks
sed -n '/^\[identity\]/,/^\[/p' druks.toml | grep '^mode ='
grep -E '^(DRUKS_AUTH_HEADER|DRUKS_UPSTREAM)=' .env
docker compose logs --tail=200 web
```

With the hosted profile, also check `docker compose logs --tail=200 caddy`.

| Symptom | Check |
| --- | --- |
| “couldn’t resolve your identity” | The proxy must send exactly one nonblank identity header. |
| “Assertion rejected” | Check `identity.jwks_url`, issuer and audience. For expiry errors, compare the clocks on the proxy and server. |
| HTTP 503 in `none` mode | This mode requires a single account. For multiple users, configure header or JWT authentication. |
