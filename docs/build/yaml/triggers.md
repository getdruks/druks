---
title: "Choose a start rule"
---

| Rule | When it starts |
| --- | --- |
| `onDemand` | A person or tool requests a run |
| `onRecordAdd` | A new row is added |
| [onRecordChange](/build/yaml/record-change) | A change matches the record rule |
| [onSchedule](/build/yaml/schedules) | A time or cron expression is due |
| [onWorkflowFinished](/build/yaml/after) | A preceding workflow finishes |
| [onEvent](/build/yaml/events) | A webhook or watcher publishes a matching event |

Put these rules under `runs`. To use a watcher on a personal sign-in, [define a workflow without a record](/build/yaml/sign-in-events). To choose whether two runs of a workflow without a record can work at once, [set `overlap`](/build/yaml/overlap).

## Which inputs can you require?

- **When someone adds a row**, workflows on that record must agree on the type of each shared input. Matching fields supply their type. Make nested row inputs optional unless they match a record field. The [add action](/build/yaml/changes#add) cannot supply nested rows.
- **On a change or schedule**, Druks supplies no explicit inputs. Require only inputs that match record fields. Make others optional and omit them from `needs`, even if they have defaults or the workflow also supports `onDemand`. You can still use `started_at` and `since`.
