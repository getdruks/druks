---
title: "Work with tickets from an agent"
---

## Choose a repository

Give `start`, `review`, `create_ticket` or `update_ticket` a repository that the [GitHub App](/services/github) can access. On first use, Software Factory registers and profiles the repository. It adds it to the project of the same name or creates that project.

## Use the Druks board

When the [tracker](/use/trackers) is **druks**, builds use the installation’s [MCP server](/operate/network) automatically. Check that the sandbox can reach `/mcp`.

Druks issues a token for the [build account](/use/assignment). Comments appear under that person’s name. The token appears in their API tokens. Druks replaces it after they revoke it.

The token permits five tools.

- `software_factory_get_ticket`
- `software_factory_add_comment`
- `software_factory_set_status`
- `software_factory_update_ticket`
- `software_factory_create_ticket`
