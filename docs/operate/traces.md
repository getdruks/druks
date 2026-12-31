---
title: "Export and inspect traces"
---

**Review the exported data below before enabling traces.** Druks exports traces only when `druks.toml` specifies the full OTLP endpoint, including its path.

```toml
[traces]
endpoint = "https://collector.example.com/v1/traces"
```

Supply collector headers as comma-separated pairs in the [secrets section](/operate/secrets) of `.env`.

```text
DRUKS_TRACES_HEADERS=x-api-key=<key>,x-team=<team>
```

Druks batches protobuf over HTTP and sends its last batch at shutdown. Standard OpenTelemetry endpoint and protocol environment variables have no effect. Apply the settings and look for `service.name=druks` and the webhook hostname in `druks.host`.

## Find a run

Search for `druks.run_id` or the `trace_id` from [JSON logs](/operate/logs). A [recovered run](/build/recovery) has a second trace.

| Span | Fields |
| --- | --- |
| Workflow execution | Workflow name, `druks.app`, `druks.run_id`, optional `druks.subject_app`, `druks.subject_type` and `druks.subject_id` |
| Durable step | Child of the workflow span. Includes time spent waiting for sandbox work. |
| `gate_wait <gate>` | `druks.gate`, `druks.run_id`. A timeout or cancellation marks an error. |
| `agent_call <agent>` | `druks.agent`, `druks.run_id`, `druks.harness`, `druks.model`, and when available, `druks.usage.*` and `druks.cost_usd` |

Agent calls inside Python steps have spans. Sandbox internals do not. Druks skips health checks and database polls for open streams.

## Repeated dashboard reads

For requests with an unsampled `traceparent` header, Druks exports only the request span, and only for HTTP 5xx responses or requests that take longer than one second. Runs keep their own traces.

Exclude spans marked `druks.repeated_read` from latency and error rates. They omit fast, successful requests.

## What leaves the server?

- Requests include the method, route template, status and, when available, `druks.account_id`, `http.request.body.size` and `http.response.body.size`. Sizes come from `Content-Length`. Webhooks have no account ID. Outbound HTTP calls include the method, destination host and status. Druks omits full paths, queries, headers and bodies.
- SQL spans omit parameter values.
- Exception spans include the type only. Failed runs also include `druks.failure_code`. Open `/runs/<run-id>` to see the full error.

For trace propagation, HTTPX sends `traceparent` only. It drops caller `tracestate` and `baggage`.
