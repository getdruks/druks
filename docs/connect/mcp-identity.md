---
title: "Use an app through MCP browser sign-in"
---

Use [browser sign-in](/connect-your-agent) to give your assistant access to public apps. Each [enabled app](/operate/mcp-access) supplies its bot’s `user_tools`. Browser sign-in excludes operator tools, admin tools and dashboard access.

## Follow your runs

When a tool starts a run, pass its ID to `get_run` as `run_id`. This tool appears when at least one app has MCP enabled. Only runs started through your own MCP conversations are visible. Other IDs return the same error as missing runs. Operator tokens do not include `get_run`.

| State | What to do |
| --- | --- |
| `scheduled`, `running`, `parked` | Check again in about 30 seconds. |
| `finished` | Read `result` for the report. |
| `failed` | Ask the app operator for the error details. |
| `cancelled` | Read `failure` for the reason. |
| `orphaned` | Stop polling and contact the operator. |

## If a tool refuses a request

Druks checks your identity with the sign-in service at sign-in and before each app tool call. The service must return HTTP 200 and identify the same person. If it refuses, the tool error points to the service for details. No work starts.

With a valid Druks token, you can still list tools and check your runs. Those calls skip the identity check.
