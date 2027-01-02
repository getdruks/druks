---
title: "Measure installation use"
---

From the Compose directory, select a range of UTC days.

```bash
docker compose exec -T web druks usage --since 2026-12-01 --until 2026-12-24
```

An admin can also request `GET /api/apps/usage/installation?since=2026-12-01&until=2026-12-24`. The JSON includes both dates. Omitting `--until` or entering a future date ends the report today.

## Read the totals

Each day groups sandbox minutes by provider and machine, and agent calls and chat turns by harness and model. Work counts on the day it ends. Open sandboxes and lost turns without an end time are excluded. By default, Drukbox retains deleted sandboxes for 30 days. Older totals can lack sandbox minutes.

| Field | Meaning |
| --- | --- |
| `machine` | Empty for the provider’s default size. |
| `harness`, `model` | Can be null. |
| `count` | Includes abandoned calls when the run ended first or repeated the step. |
| `costUsd` | Recorded cost at API prices, even for subscription use. A reported zero counts as zero. |
| `costUnknown` | Calls without stored cost, including some abandoned calls. |
| `input` | Includes cached input and cache creation. |
| `output` | Includes reasoning tokens. |

If the command fails, check the date order. Verify that Drukbox is running, supports listing deleted sandboxes and accepts the service token.
