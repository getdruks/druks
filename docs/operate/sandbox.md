---
title: "Sandbox provider settings"
---

| Key | Purpose |
| --- | --- |
| `sandbox.service_url` | Drukbox API base URL. An empty value disables sandbox-backed execution |
| `sandbox.service_token` | Drukbox API token. A [secret](/operate/secrets) |
| `sandbox.timeout` | Control-plane request timeout. The default is 180 seconds. A request for a template waits up to an hour |
| `sandbox.image` | Optional image override. If it is empty, Drukbox uses the default image of the provider. On `docker`, that is the Druks sandbox image of the installed [channel](/operate/upgrade). The override applies only on the provider of the default [machine](/operate/machines) |
| `sandbox.registry_host`, `sandbox.registry_username` | Access to private sandbox images on one registry host, for example `ghcr.io`. Set both with the password in [`REGISTRY_PASSWORD`](/operate/secrets). See [Drukbox](https://github.com/getdruks/drukbox/blob/main/docs/deploy.md#private-image-registry) |
| `sandbox.template_repository` | The repository path on that host where Drukbox publishes sandbox templates. The exe provider requires it |
| `[sandbox.host_limits]` | Hosts per provider, one `<provider> = <count>` line each, for example `exe = 28`. A provider not named has no limit. At the limit, Drukbox cannot create another host. The run then waits for a slot in the phase `queued_for_vm`, up to one host lease |
| `sandbox.proxy_url` | The secrets proxy address used by the sandbox. The `docker` installer uses the gateway of Docker's `bridge` network, by default `http://172.17.0.1:8880`. docker-sbx leaves it empty. A sandbox that sends through the proxy reaches `/mcp` at `https://druks.internal/mcp` ([`urls.mcp_url`](/operate/network)) |
| `sandbox.issuer_url` | The issuer base URL that the secrets exchange dials. The default is `http://127.0.0.1:8001`. For a Drukbox on another server, set the address of the Druks host that Drukbox reaches. The installer then serves the issuer route there ([the issuer listener](/operate/issuer)) |

`DRUKS_SANDBOX_KEYS_DIR` sets the per-host SSH private-key directory. It has
no `druks.toml` key.

[Choose a machine](/operate/machines) before you build its image.
