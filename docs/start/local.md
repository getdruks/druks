---
title: "Install Druks locally"
hideFooterPagination: true
---

Use Linux or macOS on an AMD64 or ARM64 computer. Install Docker with the Compose plugin.

On macOS, prepare [Docker Desktop](/container-runtimes/docker-desktop) or [Colima](/container-runtimes/colima) first.

**Keep port 8001 private.** Anyone who can reach the local dashboard can use your account without signing in. On macOS, the installer binds to all interfaces inside the Docker VM. Colima can forward that port to your network. Block incoming connections before installation. For shared access, [deploy a server](/operate/deploy).

## Install and check Druks

```bash
curl -fsSL https://druks.ai/install.sh | bash
```

The installer creates `~/druks`, starts Druks and builds the sandbox template for agent runs. Check the services and the health endpoint.

```bash
cd ~/druks
docker compose ps
curl -fsS http://127.0.0.1:8001/health
```

If the response is `{"status":"ok"}`, open [the local dashboard](http://127.0.0.1:8001) and [create your first agent](/start/first-run).
If the check fails, see [Startup problems](/fix/startup).

To build locally, [connect a model provider](/operate/providers) and [try the refund app](/build/first-app).
