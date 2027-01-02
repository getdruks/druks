---
title: "Find a run in the logs"
---

`worker` runs the workflows, the chat turns and the apps, and handles the webhooks and MCP calls. `web` serves the dashboard. Open the run and copy its ID. In the Compose directory, search both logs for that ID.

```bash
cd ~/druks
read -r -p "Run ID: " run_id
docker compose logs web worker | grep -F -- "$run_id"
```

To follow the services as work runs, use `docker compose logs -f web worker drukbox`.

## Choose a log format

Set `log_format` before the first table in `druks.toml` and restart Druks. This setting has no environment variable.

```toml
log_format = "json"
```

The default `text` format uses `<time> <level> <logger> <message>`. Tracebacks can span lines. DBOS, FastMCP and uvicorn use their own text formats.

With `json`, each line is an object with UTC `time`, `level`, `logger`, `message` and `exception`. The exception contains the traceback or null. DBOS, FastMCP, uvicorn and migration logs use the same format on stderr. With [tracing enabled](/operate/traces), records in exported spans also include hexadecimal `trace_id` and `span_id`. Logs for [repeated reads](/operate/traces#repeated-dashboard-reads) have no trace ID.
