---
title: "Connect a model provider"
---

Open **Settings → Providers** to connect your personal subscription. Admins can also set an API key for the installation. Druks cannot use a CLI login from your computer.

For subscriptions, the provider row shows weekly usage when available. Open **Manage** for the five-hour quota, login status and model list timestamps.

## Claude

Your installation offers one sign-in method. **Manage** shows logins and setup tokens separately. Connecting either replaces your previous Claude credential.

- **OAuth** is the default. Open **Manage** and sign in. Select **Reconnect** before the login expires. A token refresh does not extend the login. Druks sends a reminder three days before it expires.
- **Setup token**. Run `claude setup-token` and paste the result into Providers. The token grants `user:inference` only. It expires after one year. Druks cannot refresh it or check the remaining quota.

To offer a setup token on a self-hosted server, set this in [druks.toml](/operate/toml).

```toml
[providers.anthropic]
sign_in = "setup_token"
```

## ChatGPT

In ChatGPT, open **Settings → Security** and enable **device code authorization for Codex**. A managed workspace can require admin approval. Return to Providers and follow the device sign-in steps for OpenAI.

## API keys

On your own server, you can [install a provider key from a file](/operate/provider-key). To manage it in the dashboard, follow these steps.

**Limit each key to the required service.** The secrets proxy supplies it on every path of the provider’s API host. Cloudflare Workers AI and Infomaniak share a host with other APIs.

1. As an admin, open the provider or select **Add provider** for another OpenCode provider. The list shows providers supported with one API key.
2. Enter the key and any required settings. For example, `AZURE_RESOURCE_NAME` takes a name with letters, digits, dots, hyphens or underscores. Settings are public configuration. Keep secrets in the key field. For Bedrock, use a Bedrock API key.
3. Select **Save** and check provider status. An HTTP 401 rejects the key. Other responses can pass this check even if the provider has no model list at that URL.

Druks refreshes the Models.dev catalog daily. It lists models that support tools and use the provider’s SDK and host. Removing the key removes an added provider.

[Choose a model](/operate/models) · [Diagnose startup](/fix/agent)
