---
title: "Configure the MCP catalog"
---

The catalog defines server configurations. The directory lists servers that admins can add in **Settings → MCP**.

| Variable | File contents |
| --- | --- |
| `DRUKS_MCP_CATALOG` | Server definitions. The packaged JSON contains an empty `mcpServers` map. |
| `DRUKS_MCP_DIRECTORY` | Server names mapped to `title`, `description` and `url`. The packaged JSON lists vendor-hosted servers. |

Mount your file and set the variable to its path in the container. A missing catalog prevents startup. Keep tokens out of these files. For an entry with `"auth": {"type": "static"}`, select **Set key** on the server row.

## Directory example

```json
{"grafana": {"title": "Grafana Cloud", "description": "Dashboards and alerts", "url": "https://grafana.example.com/mcp"}}
```

Replace the example URL with your server’s MCP endpoint. Each directory entry uses OAuth. Druks registers a client dynamically or uses a [linked service](/operate/mcp). If the provider does not support dynamic registration, open **OAuth client**, copy the redirect URI and register a confidential client with the provider. Enter the credentials on the server row.

Add an unlisted server as a custom server. It can use OAuth if it publishes discovery metadata. Select **Connect** to enable it.
