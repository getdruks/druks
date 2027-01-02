---
title: "Install a model provider key from a file"
sidebarTitle: "Provider key file"
---

Use a provider from **Settings → Providers → Add provider** that needs only an API key. For Anthropic, OpenAI, Amazon Bedrock, Azure, Cloudflare Workers AI or Infomaniak, [use the dashboard](/operate/providers#api-keys).

**The file replaces any key you pasted for this provider.** Removing the file later will not restore that key.

## Configure OpenRouter

1. In `~/druks/druks.toml`, use the Models.dev provider ID for the table and your provider’s model ID for `model`. Druks adds the `openrouter/` prefix.

```toml
[providers.openrouter]
model = "anthropic/claude-sonnet-5.6"
```

2. Save the key as `providers.openrouter.api_key` in your [secrets directory](/operate/secrets#secret-files). Create `~/druks/secrets/` if needed. Restrict read access to the user running Druks. Keep the key out of `druks.toml`.
3. If you created the directory, mount it by merging this into `~/druks/compose.override.yaml`.

```yaml
services:
  web: &secrets
    environment:
      DRUKS_SECRETS_DIR: /run/secrets
    volumes:
      - ./secrets:/run/secrets:ro
  worker: *secrets
```

4. From `~/druks`, run `docker compose up -d --force-recreate web worker`. Check for **Managed by configuration** in **Settings → Providers**. A missing model or key file prevents startup.

## Change the model or key

If the shared defaults lack a working credential, Druks selects the first configured model and runs it with OpenCode on the provider’s key. Changing `model` later leaves working defaults in place. Select the model in **Settings → Instructions**.

To rotate the key, replace the file and restart `web` and `worker`. To remove the provider, choose another default first, then remove both the table and the file and restart `web` and `worker`.
