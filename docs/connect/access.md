---
title: "Who can configure a service?"
sidebarTitle: "Service access"
---

Open **Settings → Connections**. Select **Connect** for a service. An admin sets up shared credentials. Every app using a shared key gets its permissions.

For a personal sign-in, open the service and select **Connect** beside **Your account**. Choose which apps and workflows may use that sign-in. Each step requests [its own permissions](/build/yaml/access).

## Needs attention

Druks checks pasted keys daily. If the provider rejects a key, an admin must replace it. A timeout does not change the status. This check excludes Amazon S3, Cloudflare, Telegram, Twilio and Microsoft services.

If a service client receives HTTP 401 for a personal sign-in, Druks requests a new token and retries once. If the provider refuses the refresh, Druks ends the sign-in.

When a provider ends your sign-in, open the notice in **Inbox** and select **Open Connections** to reconnect. If the service is disabled, remove the sign-in under **Services that are off**.

## Missing service

A service appears when an enabled app uses the service, a YAML manifest names it or `druks.toml` enables it. A new installation enables services that ship watchers.

On Cloud, an admin can configure services that appear here. The Cloud portal has no control to enable a missing service.

If you run the server and the service needs an optional package, install the extra with the [service slug](/connect/hosts) in the runtime image. To enable it, set `enabled = true` under `[services.<slug>]` and restart Druks. An explicit `false` disables the service.

## Read-only fields

With only `enabled` set, admins can edit the connection. Adding a service field to `druks.toml` removes **Change** and prevents disconnection in Druks. Put plain values in the table and secrets in `DRUKS_SECRETS_DIR/services.<slug>.<field>`. An admin may still need to select **Connect** to authorize the service.

Restart after changes. Changing a plain field ends existing sign-ins. Replacing a secret file keeps them. Removing the table leaves the credentials on the editable card.

[Service directory](/services) · [Secrets](/operate/secrets)
