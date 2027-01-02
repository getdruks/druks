---
title: "Deploy a server"
---

Use Docker Compose to run your own server. The stack includes Postgres 16 and Redis. An external database needs Postgres 16 or later. [Druks Cloud](/start/cloud) handles deployment for you.

1. Choose a [sandbox provider](/operate/machines). For exe.dev, prepare the [registry and template repository](/operate/sandbox). Check `tailscale status` and [allow sandbox access to the private proxy](/operate/credentials#network-requirements).
2. Start the installer. Replace `exe` with your provider. Omitting the provider on a new host selects local Docker, which starts without dashboard authentication or Caddy.

```bash
curl -fsSL https://druks.ai/install.sh | DRUKS_PROVIDER=exe bash
```

3. In `~/druks/druks.toml`, supply missing settings and [public addresses](/operate/network). Supply [secrets](/operate/secrets) separately.
4. [Protect the dashboard](/operate/identity). Allow only the intended admin through the proxy. The first account becomes both admin and default account.
5. Run the installer again to apply migrations and start services. If you pinned a release, replace the first command below with the [exact release command](/operate/upgrade#apply-an-exact-release).

```bash
curl -fsSL https://druks.ai/install.sh | bash
cd ~/druks
docker compose ps
curl -fsS http://127.0.0.1:8001/health
```

Look for `{"status":"ok"}` from `web` and for a `worker` that is up. Sign in through the proxy. Verify your account in **Settings → People** before [giving the team access](/operate/teams).

[Test a sandbox](/fix/agent#check-a-self-hosted-sandbox) (about one VM minute) · [Create your first agent](/start/first-run) · [Check a failed start](/fix/startup)
