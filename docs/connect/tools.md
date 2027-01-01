---
title: "Operator MCP tools"
---

A [personal access token](/connect/tokens) gives an assistant the operator tools at `/mcp` that your account can use. Installed apps can add tools. Call `tools/list` for the current list.

| Task | Tools |
| --- | --- |
| Find active work | `list_open_subjects` |
| Review a question | `get_gate`, `answer_gate` |
| Inspect a run | `get_agent_call`, `list_run_secrets` |
| Control a run | `cancel_run`, `retry_run` |
| Check usage | `get_usage` |
| Manage [schedules](/use/schedules) | `list_schedules`, `create_schedule`, `change_schedule`, `stop_schedule` |

## Follow a run

Call `list_open_subjects`. Use the workflow’s `run` ID for run and gate tools and `latestAgentCall` for `get_agent_call`. While waiting, poll about every 30 seconds.

Call details include the last 8 KiB of the transcript, the last 4 KiB of stderr and up to 4 KiB of artifact data.

`list_run_secrets` lists sandbox deliveries in time order. Each entry identifies the sandbox and secret. It shows a fingerprint and expiry or a reason for failure. Druks omits secret values and repeat deliveries of the same value to the same sandbox.

## Answer a decision

Call `get_gate` with the run ID. For an external decision, direct the person to `ask.url`. For `ask.presentation: in_app`, send `answer_gate` the same `run` and `parkedAt` plus the chosen `control`.

Use the ID from `ask.controls`. For example, a [YAML approval](/build/yaml/approval) labels `continue` as **Approve** and `stop` as **Reject**.

| Argument | When to send it |
| --- | --- |
| `answers` | Map each question ID to its answer. |
| `edits` | On approval, map changed field names from `ask.editable_texts` to the final text. |
| `note` | Include the reviewer’s instructions for `request_changes`. Required when the control has `note_required: true`. |

Read `result` and `message`. The first accepted answer returns `answered`. A repeat for that round returns `already_answered`.

When `ask` has `allows`, `answer_gate` returns `GATE_ANSWER_NOT_ALLOWED`. Only the person can [allow a workflow to use a login](/use/workflow-browser). Send them to the run page.

## Tool errors

Each error has `code`, `message` and `retryable`. Only retry when `retryable` is true. Read the current state first.

- `GATE_ROUND_STALE` and `RUN_NOT_ACTIVE` identify changes in run state.
- `VALIDATION_ERROR` names the fields that the route rejected.
- `INVALID_TOOL_ARGUMENTS` means a missing or unknown argument, a `null` the schema disallows, or an invalid path value such as `..`. Druks stops before it sends a request.
- `HTTP_<status>` identifies a refusal without a specific code.
