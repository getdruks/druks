---
title: "Connect your agent"
description: "Connect an assistant to Druks with a personal access token or through the sign-in service."
icon: "plug"
---

Druks serves a stateless, streamable HTTP endpoint at `/mcp`. An operator's tools come
from the agent-tagged API routes. The platform contributes these tools:

- `list_open_subjects`
- `get_gate`
- `answer_gate`
- `get_agent_call`
- `list_run_secrets`
- `cancel_run`
- `retry_run`
- `get_usage`
- `list_schedules`, `create_schedule`, `change_schedule`, and `stop_schedule`.
  See [schedules](chat.md#schedules).

Each installed app can add its own tools. `tools/list` is the live catalog.
An operator sends a personal access token in
`Authorization: Bearer <token>`. Mint and revoke tokens in
**Settings → API tokens**. See
[personal access tokens](configuration.md#personal-access-tokens) for token
lifecycle and incident steps. A tool about a run or an agent call answers only
when the token's account can use the run's app.

If the installation configures the [sign-in endpoints](configuration.md#managed-services),
a person can connect without a personal access token. The assistant opens the
sign-in service in the browser. After sign-in and consent, the assistant keeps
the token that Druks gives it. A person sees and calls the `user_tools` of each
app with [MCP](chat.md#mcp) turned on. This sign-in gives no operator
tools, admin tools, or dashboard access.

With MCP on for one or more apps, a person also sees `get_run` beside the
`user_tools`. A Bot tool that starts a run gives its id. The assistant passes
that id as `run_id` to `get_run`. The answer gives the run's `state`.
At `finished`, `result` gives the same text that Druks reports to the
person's conversation. At `failed`, `failure` says that the run failed, with
no error details. Only the app's operator sees the error. At `cancelled`,
`failure` gives the reason for the cancel.

While the state is `scheduled`, `running`, or `parked`, the assistant waits
about 30 seconds before it calls again. It stops at `finished`, `failed`,
`cancelled`, or `orphaned`. A person can read only runs that their own MCP
conversations started. Other run ids give the same error as missing runs.
An operator's personal access token does not get `get_run`.

Druks asks the sign-in service's identity endpoint at sign-in and before each
call of a Bot's tool. It does not ask for the tool list or `get_run`.
The identity request sends the person's token and authenticates with the
installation's token. The call continues only when the endpoint answers `200`
and names the person who signed in.
Otherwise the tool fails and no work starts. The error gives the sign-in
service's address as the place to see why. Druks does not know the reason.

With a valid Druks token, a person can still read their runs after the
sign-in service refuses new work.

## Which URL

Use the public integrations host as the canonical address:
`https://druks.example.com/mcp`. The `DRUKS_WEBHOOK_HOST` listener also serves
webhooks. See
[expose the public surfaces](deployment.md#4-expose-the-public-surfaces).
The sign-in callback is `https://druks.example.com/mcp/auth/callback`.
Discovery uses `/.well-known/oauth-protected-resource/mcp` and
`/.well-known/oauth-authorization-server/mcp` on that host.
The dashboard host also serves `/mcp` in front of its identity gate. A
[local install](full-local.md) answers at `http://127.0.0.1:8001/mcp`.

## Claude Code

```bash
claude mcp add --transport http druks https://druks.example.com/mcp --header "Authorization: Bearer <token>"
```

For a person's sign-in, omit the header:

```bash
claude mcp add --transport http druks https://druks.example.com/mcp
```

Open `/mcp` in Claude Code and select the sign-in action for Druks.
Complete the browser steps at the sign-in service and the consent page.

## Codex

Put the token in the environment. For example, use
`export DRUKS_PAT=<token>`. Then add this configuration to
`~/.codex/config.toml`:

```toml
[mcp_servers.druks]
url = "https://druks.example.com/mcp"
bearer_token_env_var = "DRUKS_PAT"
```

For a person's sign-in, omit `bearer_token_env_var`. Then use the assistant's
MCP sign-in action and complete the browser steps. Redis keeps the sign-in
state across a Druks restart. When the token expires, sign in again.

## What to expect

These details apply to an operator's tools:

- **Discovery first.** There is no push channel. The agent calls `list_open_subjects`
  first. It polls approximately every 30 seconds during a wait. Each workflow
  `run` supplies the gate and run tools. `latestAgentCall` supplies
  `get_agent_call`. `list_run_secrets` takes the `run` and returns the secrets
  that the sandboxes of the run got from Druks, oldest first. Each line names the
  sandbox and the secret. It gives a fingerprint of the value and its expiry, or
  the reason that the sandbox got no value. A sandbox that gets the same value
  again adds no line. It never returns a value.

  An app tool opens work that enters the same flow. The agent calls
  `get_gate` before `answer_gate`. It copies the `parkedAt` value without a change.
  This value identifies the exact question. A second answer for the same
  `parkedAt` returns `already_answered`. When the ask has `app_changed_at`, the
  [app changed after the question](deployment.md#runs-that-go-on-in-a-new-version).
  The agent copies this value to `appChangedAt`. Without it, Druks refuses the answer
  with `GATE_APP_CHANGED`.
- **Bounded responses.** Tool reads use fixed windows. Call detail contains an
  8KiB transcript tail, a 4KiB stderr tail, and a 4KiB artifact section. These
  values are tails, not full payloads.
- **One error shape.** Every tool failure is one JSON object,
  `{"code", "message", "retryable"}`. Codes such as `GATE_ROUND_STALE` and
  `RUN_NOT_ACTIVE` are stable match values. A refusal without its own code
  has `HTTP_<status>`. A value that the route refuses has `VALIDATION_ERROR`,
  and the message names each field. A call with an argument that the tool
  does not declare, without a required argument, with a null for an argument
  whose schema does not accept null, or with a path value such as `..` has
  `INVALID_TOOL_ARGUMENTS` and fails before Druks sends a request.
  `retryable` is `true` only when the agent can read the state again and
  retry.
