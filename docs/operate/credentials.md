---
title: "How a sandbox gets a credential"
---

A sandbox sends a placeholder to a [configured host](/connect/hosts). The secrets proxy supplies the real credential on HTTPS requests. Subscription tokens stay outside the sandbox. With `docker-sbx`, the daemon replaces placeholders itself.

## Network requirements

**Keep the proxy private. Anyone who can reach the proxy can send it requests.**

- `drukbox-exchange` caches issuer values in memory. It listens at `127.0.0.1:8781` for the proxy and Drukbox API. It reaches Druks at `sandbox.issuer_url`, normally `http://127.0.0.1:8001`. For separate servers, [configure the private issuer](/operate/issuer).
- `drukbox-proxy` listens on port 8880 at the host in `sandbox.proxy_url`. Local Docker uses its bridge gateway, usually `http://172.17.0.1:8880`. Remote providers need an address the sandbox can reach. For exe, allow `tag:sandbox` to reach the Druks host’s tailnet address on `tcp:8880`. Leave `proxy_url` empty for `docker-sbx`.

On first start, the proxy writes its certificate authority to `secrets_proxy_ca`. Only the proxy user can read the key. The Drukbox API mounts the volume read-only and reads the certificate from `SECRETS_PROXY_CA_FILE`. A sandbox with secrets installs it at boot.

## Renewal and revocation

The issuer checks the sandbox bearer token on `GET /api/secrets/<identity id>/<name>`. It returns `value` and `expires_at`. When a credential changes, Druks requests a refresh from the Drukbox API for each live sandbox that holds it.

Druks revokes the identity before deleting a sandbox. The issuer also rejects a finished run’s identity before cleanup. The hourly `release_orphan_boxes` task releases abandoned sandboxes. Drukbox releases any remaining ones when their leases expire.

Run `druks doctor` and check `drukbox` for the exchange status. See [Drukbox key rotation](/operate/rotate).
