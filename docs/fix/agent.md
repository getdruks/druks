---
title: "An agent cannot start"
---

## No model can run this agent

1. Open **Settings → Providers**. Check the [subscription or API key](/operate/providers) for the selected model. Reconnect your subscription if it expired. A CLI login on your computer does not connect Druks.
2. If the run uses a shared key, ask your admin to check the provider. For Chat, check [your model preference](/use/preferences). For a saved agent, check [who pays](/use/agent-access).
3. If the error says the model has no harness, ask an admin to choose an available model in [Settings → Instructions](/operate/models) or clear the app’s override. A model ID needs the form `provider/model`.

If a run already started, [check its last step](/fix/runs) before retrying. On Druks Cloud, give the cloud owner the error and the affected run.

## Check a self-hosted sandbox

From the server’s Compose directory, run the basic checks.

```bash
docker compose exec web druks doctor
docker compose logs --tail=200 drukbox
```

- **Drukbox unreachable.** Check that `sandbox.service_url` in `druks.toml` matches the running service.
- **Exchange unavailable.** If the `drukbox` check reports `exchange:`, run `docker compose up -d drukbox-exchange` and check `docker compose logs --tail=200 drukbox-exchange`. Without the exchange, [credential placeholders](/operate/credentials) cannot resolve.
- **Checks pass but the agent still fails.** Run `docker compose exec web druks doctor --sandbox`. This creates, connects to, reattaches to and releases a real host. Allow about one VM minute of provider capacity.

## A sandbox appears stuck

Check the transcript and stderr, then the [worker and Drukbox logs](/operate/logs). Druks reconnects over SSH for up to five minutes after temporary errors. A worker restart follows [workflow recovery rules](/build/recovery) and may start a new agent process.
