---
title: "Rotate a vault key"
---

**Keep the old key while any stored value depends on it.** `DRUKS_SECRETS_KEY` protects vault entries, including GitHub App keys, browser states and app secrets. Changing this key also requires [MCP users to sign in again](/operate/mcp-access).

Generate a base64-encoded 32-byte master key.

```bash
python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'
```

In `~/druks/.env`, put the new key first. Replace both placeholders. Keep all existing keys, separated by commas.

```text
DRUKS_SECRETS_KEY=<new>,<old>
```

Run `docker compose up -d` from `~/druks`. Druks encrypts new values with the first key and can decrypt existing values with any listed key.

`SECRETS_KEY` is a separate Drukbox key for sandbox secrets. Rotate it separately, using the same order.

## If you lose a key

A value that none of the remaining keys can decrypt is lost. Reconnect affected OAuth accounts and subscriptions, replace static credentials and sign in to affected browser profiles again.
