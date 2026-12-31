---
title: "Prepare Colima on macOS"
sidebarTitle: "Colima"
hideFooterPagination: true
---

Colima runs Docker in a Linux virtual machine (VM). Install [Colima](https://colima.run/docs/), the Docker CLI and the Compose plugin. Allow about 11 GB of free space for the initial images, plus room for your data and agent runs.

**Block incoming connections to port 8001 on your Mac.** Colima can forward this port to your network. Anyone who reaches the local dashboard can use Druks without signing in.

## Start a VM

Give each local installation its own Colima profile. The sandbox services use fixed ports and cannot share one Docker host.

```bash
colima start druks --cpu 4 --memory 8 --disk 60 \
  --vm-type vz --mount-type virtiofs --activate=false
export DOCKER_CONTEXT=colima-druks
```

The flag keeps your default Docker context. Run the `export` command in each new terminal where you manage Druks.

## Give the sandbox services access to Docker

Create the installation directory and read the Docker socket’s group ID inside the VM.

```bash
mkdir -p ~/druks
colima ssh druks -- stat -c '%g' /var/run/docker.sock
```

Add the following to `~/druks/compose.override.yaml`. Replace both instances of `991` with the printed number. The installer preserves this file but resets `DRUKS_DOCKER_GID` in `.env` to `0` on macOS.

```yaml
services:
  drukbox:
    group_add: ["991"]
  drukbox-exchange:
    group_add: ["991"]
```

## Check the sandbox

[Install Druks in this terminal](/start/local#install-and-check-druks). Once the dashboard responds, test the Docker connection.

```bash
cd ~/druks
docker compose exec web druks doctor --sandbox
```

Look for a passing `sandbox_e2e` check. If it fails, [check the Colima profile](/fix/colima).
