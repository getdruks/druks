---
title: "When a provider reaches its limit"
---

Open the run to see the next attempt. Druks checks usage hourly during a wait. If the account, model or billing method changes, Druks retries when it detects the change. If your sign-in expires, reconnect before the next attempt or the call fails.

| Reason for the wait or failure | What happens |
| --- | --- |
| Subscription limit with a reset time | Druks retries shortly after the last relevant reset. An account limit affects all models. A model limit affects only that model. |
| Usage check fails or shows no limit | Druks checks again in five minutes. A second unexplained refusal fails the call. |
| API key limit | Druks retries once after five minutes. |
| API key without credit | Druks asks the provider again every five minutes until the key has credit or you cancel the run. One small request asks for all runs that wait for the same model and key, and it starts no sandbox. |
| Subscription with a setup token that cannot report usage | The call fails immediately. |

**To end a wait for credit, add credit at the provider.** The runs usually continue within five minutes. To continue immediately, save the key again in Settings → Providers, the same one or another. Codex uses the same error for used-up credit and an organization’s usage limit, so Druks waits for both.

This works with each provider that reports used-up credit with the HTTP status 402 or in its message. Anthropic and OpenAI name it in their message. Most other providers use 402. The small request can fail to show whether the key has credit, for example when a little credit is left that pays for the request but not for a call. One call then retries each hour for all the runs.

For an hour after a subscription limit blocks a model, new calls with the same model and sign-in can wait without starting another sandbox. A reset or fresh quota can end the wait sooner. An API key without credit holds new calls in the same way. Calls with a running sandbox and calls inside a Python `@step` still contact the provider.

An agent call inside a Python `@step` fails at the limit or without credit. Other workflow calls can wait. Chat reports changes to the retry time. See [Notifications](/use/notifications) for long waits.

## What survives a wait

Druks releases the sandbox. Claude, Codex and OpenCode can resume an existing session without a browser. Codex requires the same account and billing method.

**Ask the agent to push repository changes as it works.** Druks excludes `~/work/repo` and `~/work/related`. For a resumed session it restores up to 100 MiB of other files from `~/work`. If the total exceeds that limit or transfer fails, the call continues without files. Check the log for the reason.

Saved files stay with the session artifacts and can contain secrets. A new session starts without those files.
