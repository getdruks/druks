---
title: "Run the calls server"
---

Add this optional service to `~/druks/compose.override.yaml` to stream calls between Twilio and the Voice model.

```yaml
services:
  calls:
    image: ghcr.io/getdruks/druks-calls:latest
    restart: unless-stopped
    network_mode: host
    environment:
      DRUKS_URL: http://127.0.0.1:${DRUKS_WEB_PORT:-8001}
```

Run `docker compose up -d calls` from `~/druks`. Check `docker compose ps calls`. The server listens on `127.0.0.1` at `PORT` (default `8002`). `DRUKS_URL` is
the address where it reaches Druks. Without `DRUKS_URL`, it reads the Druks
address of each call from the `X-Druks-Url` header of the stream, and refuses a
stream without one. In this mode, configure the proxy to overwrite `X-Druks-Url` and discard the caller’s value. Druks supplies credentials for each call. The calls server keeps no files, and no key but the one of a trace collector that you give it. That includes the `/mcp` address:
`urls.mcp_url`, else `/mcp` on the webhook address. The calls server must reach
that address.

In a hosted installation, Caddy passes `/_calls/*` to the calls server, on the webhook host and on the
`:8000` listener, with the WebSocket upgrade. The call token in the path
authenticates each stream.

The image changes only when the calls server changes. A Druks upgrade therefore
restarts it, and ends its live calls, only when a new calls image exists.

[Connect Twilio and Voice](/services/calls).

## Export traces

**Review what leaves the server below before you turn traces on.** The calls server exports traces only when its environment names a collector.

No words of the caller or of the Voice model leave the server. The prompt, the arguments and the result of a tool, and the text of an error stay there too. The names of the tools, the times, the token counts and the ID of the call's conversation in Druks leave.

To send traces, add `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the `environment` of the `calls` service. Give the full OTLP endpoint of your collector, including its path. Supply collector headers in `OTEL_EXPORTER_OTLP_TRACES_HEADERS`. To tell two versions of the server apart, name the version in `OTEL_RESOURCE_ATTRIBUTES`, for example `service.version=2027-01-01`.

The calls server sends protobuf over HTTP, with `service.name=druks-calls`. Each call is one trace. Search for `conversation.id`. The `call`, `conversation` and `turn` spans carry it. Find the other spans through the trace. When Druks [exports traces](/operate/traces) too, its spans for the requests of a call are in the trace of that call.

| Span | Fields |
| --- | --- |
| `call` | `conversation.id`. It lasts from the start of the stream to its end. |
| `POST` | A request to Druks: `http.method`, `http.status_code` |
| `MCP send <method> <tool>` | A message to the tools of Druks. No fields. |
| `conversation` | `conversation.id` |
| `turn` | `conversation.id`, `turn.number`, `turn.duration_seconds`, `turn.was_interrupted`, and on a Google model `turn.user_bot_latency_seconds` |
| `llm_setup` | `gen_ai.request.model` |
| `llm_response` | `gen_ai.request.model`, `gen_ai.response.time_to_first_chunk`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `llm.interrupted` |
| `llm_tool_call` | `gen_ai.tool.name`, `tool.cancelled` |

Read these with care:

- **A stream that the server refuses** also has a `call` span, with no `conversation.id`. Count calls by `conversation.id`.
- **`turn.was_interrupted`** can be true on the last turn of a call, because the end of the call ends a turn that is still open. Do not count that turn as an interruption by the caller.
- **`turn.user_bot_latency_seconds`** is the time from the caller's last word to the reply. Only a call on a Google model has it. In that call the calls server finds the end of the caller's speech itself. In a call on an OpenAI model, OpenAI finds it.
- **`gen_ai.response.time_to_first_chunk`** is the time to the first sound of a reply. Where it starts depends on the model:
  - **OpenAI, a reply to the caller's speech:** when OpenAI reports the end of that speech. It leaves out the silence that OpenAI waits for before it reports.
  - **OpenAI, the greeting and a reply after a tool:** when the calls server asks for the reply. It leaves out the time of the tool. A reply that only calls a tool has no value.
  - **Google, the greeting and a reply to the caller's speech:** when the calls server ends the caller's turn.
  - **Google, a reply after a tool:** the timer does not start again. When the model calls a tool before it speaks, one span covers the tool and the answer, and its time includes the tool. When the model speaks before the tool, the speech after the tool has no value.
  - **A reply that the caller interrupts, or a call that ends, before the first sound:** the value is the time until that moment. Leave out the replies with `llm.interrupted` when you compare times.

A tool of Druks that fails gives its error to the Voice model as its result. Its `llm_tool_call` span shows no error.
