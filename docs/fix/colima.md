---
title: "Druks fails to start on Colima"
---

Use `export DOCKER_CONTEXT=colima-druks` in the terminal if you followed the [Colima setup](/container-runtimes/colima).

## The dashboard opens the wrong installation

If two VMs forward port 8001, the first one to bind gets the port. Stop the other VM. To use a different port, change `DRUKS_WEB_PORT`, `DRUKS_UPSTREAM`, `[urls].endpoint` and `[sandbox].issuer_url` together.

## The sandbox check fails

If `druks doctor --sandbox` reports a Docker socket permission error, [check the group ID](/container-runtimes/colima#give-the-sandbox-services-access-to-docker). After you correct the override, run `docker compose up -d` from `~/druks` and repeat the check.

## The VM reports disk errors

Free space on your Mac. If the disk filled while Colima was writing, the VM can continue to report I/O errors. Deleting and recreating the VM normally reuses the same disk.

**Back up your database and any other volumes you need.** Only use the following command to discard the entire `druks` VM and its data, including Postgres. Files in `~/druks` on your Mac remain.

```bash
colima delete druks --data
```

[Create a new VM](/container-runtimes/colima) before you reinstall.
