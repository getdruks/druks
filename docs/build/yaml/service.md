---
title: "Declare a Service file"
sidebarTitle: "Service"
---

Use a Service file for an HTTPS API that accepts a shared secret. The YAML `name` identifies the service across the installation. Give `host` without a scheme, port or path.

```yaml
apiVersion: druks/v1
kind: Service
name: acme_orders
description: Read customer orders.
host: orders.acme.example
secrets:
  - name: api_key
    label: API key
    help: Paste the key from the orders dashboard.
    header: X-Api-Key
```

## Configure the service card

After [installation](/operate/install-files), an admin enters the values under **Settings → Connections**. Until then, `druks doctor` reports the service as pending.

- `secrets` lists at least one credential. Use `label` for the field title and `help` for instructions.
- `facts` lists optional plain text fields, such as an account ID. Use `name`, `label` and `help`. Each name must be unique across both lists.

To disable the service, use its `[services.<slug>]` table in `druks.toml`. A Service file has no personal sign-in. You cannot use its name as a record field type.

## Send credentials

With `header`, both the service client and the sandbox secrets proxy send the exact value from the card. For bearer authentication, set `header: Authorization` and tell the admin to paste `Bearer ` followed by the key.

Without `header`, the service client omits the secret. The proxy uses `Authorization: Bearer <key>` when a step requests the secret.

## Call the API

`get_client()` creates a client for `https://<host>`. It fails if the card lacks a secret with a declared header. Save the missing value on the card.

| Method | Result |
| --- | --- |
| `request` | Decoded JSON |
| `send` | HTTP response |
| `stream` | Open response for the caller to read |

An HTTP error includes the request, status and response. Druks hides exact copies of the sent secrets in the response. A connection error shows the request and failure type. Errors in your own `stream` block propagate unchanged.

[Poll the API with a watcher](/build/yaml/poll)
