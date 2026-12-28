---
title: "Inspect execution settings"
---

If your app starts a CLI inside its sandbox, declare an [instruction](/build/python/instructions) for the operator to configure in **Settings → Instructions**. To read those settings without starting an agent call, use `get_config()` inside `run()` or a `@step`. This example assumes a `NightWatch.auditor` instruction.

```python
config = await NightWatch.auditor.get_config()
config.harness
config.model_id
config.model
config.effort
config.billing
config.secrets
```

- `harness` is `"claude"`, `"codex"`, `"opencode"`, or `"pi"`.
- `model_id` is the model as that CLI names it, without the provider prefix.
- `model` is `"provider/model"`.
- `effort` is the configured reasoning effort.
- `billing` is `"subscription"` or `"api_key"`.
- `secrets` holds the Drukbox entries that put the key in the VM as a
  placeholder.

`get_config()` returns an `AgentConfig` inside a workflow. This temporary value
contains shared execution settings and the run account's selected credential.
Druks resolves it at call time, as it does for an agent call. It stores no
personal preferences and has no database table. `get_config()` raises before
any sandbox work when there is no login or no key.

A subscription supplies a login for one provider through the [credential proxy](/operate/credentials). A nested CLI for another provider needs `api_key` billing. Read its placeholder from `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `CODEX_API_KEY` for Codex.
