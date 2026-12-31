---
title: "Prepare Docker Desktop on macOS"
sidebarTitle: "Docker Desktop"
hideFooterPagination: true
---

Druks uses [host networking](https://docs.docker.com/engine/network/drivers/host/#docker-desktop) to serve the dashboard. Use Docker Desktop 4.34 or later.

1. Open Docker Desktop and sign in to your Docker account.
2. Open **Settings → Resources → Network**.
3. Select **Enable host networking**.
4. Select **Apply & restart**.

When Docker Desktop starts again, [install Druks locally](/start/local).
