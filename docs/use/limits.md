---
title: "When a provider reaches its limit"
---

Open the run to see the next attempt. Druks checks usage hourly during a wait. If the account, model or billing method changes, Druks retries when it detects the change. If your sign-in expires, reconnect before the next attempt or the call fails.

| Reason for the wait or failure | What happens |
| --- | --- |
| Subscription limit with a reset time | Druks retries shortly after the last relevant reset. An account limit affects all models. A model limit affects only that model. |
| Usage check fails or shows no limit | Druks checks again in five minutes. A second unexplained refusal fails the call. |
| API key limit | Druks retries once after five minutes. |
| Subscription with a setup token that cannot report usage | The call fails immediately. |

For an hour after a subscription limit blocks a model, new calls with the same model and sign-in can wait without starting another sandbox. A reset or fresh quota can end the wait sooner. Calls with a running sandbox and calls inside a Python `@step` still contact the provider.

An agent call inside a Python `@step` fails at the limit. Other workflow calls can wait. Chat reports changes to the retry time. See [Notifications](/use/notifications) for long waits.

## What survives a wait

Druks releases the sandbox. Claude, Codex and OpenCode can resume an existing session without a browser. Codex requires the same account and billing method.

**Ask the agent to push repository changes as it works.** Druks excludes `~/work/repo` and `~/work/related`. For a resumed session it restores up to 100 MiB of other files from `~/work`. If the total exceeds that limit or transfer fails, the call continues without files. Check the log for the reason.

Saved files stay with the session artifacts and can contain secrets. A new session starts without those files.
