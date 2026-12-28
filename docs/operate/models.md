---
title: "Set shared execution defaults"
---

As an admin, open **Settings → Instructions**. Choose the agent program (harness), model, billing, effort, fast mode and timeout. Instruction overrides take precedence except for [saved agents](/use/agents), which use their own model and effort. A timeout declared in code overrides the installation timeout.

| Harness | Billing | Workflow effort |
| --- | --- | --- |
| Claude Code | Anthropic plan or key | Configured level |
| Codex | OpenAI plan or key | `max` becomes `xhigh` |
| Pi | Anthropic or OpenAI key | Configured level |
| OpenCode | Key for the selected provider | Highest supported level up to the configured value |

Effort levels are `low`, `medium`, `high`, `xhigh` and `max`. Chat uses the same selection rule as OpenCode. If no level fits, the harness chooses. An active chat keeps its effort.

**Include apps** is off by default. Turn it on to load subscription connectors or ChatGPT apps in the run’s sandbox. Check [agent access](/use/agent-access) for public agents. For personal Chat, [choose a plan](/use/preferences).

## Model availability

[Connect a provider](/operate/providers) to enable its models. Use `provider/model` IDs. OpenCode uses the provider key placeholder and plain sandbox settings. Name an Azure deployment after the Models.dev model ID.

If a model is missing, open **Settings → Providers → Manage**. Check the last token refresh, quotas and catalog timestamp.

Claude keeps separate model lists for logins and setup tokens. ChatGPT has one per plan. Each provider shares one list for API keys. Druks can show that list until the subscription list arrives.

Added providers use Models.dev. A custom sandbox with an older Codex can reject a model from the [installed toolchain](/build/python/sandbox).
