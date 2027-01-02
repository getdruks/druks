---
title: "Start on a schedule"
---

Use a five-field cron expression for recurring work or a `time` field for one start per row. Neither supplies inputs. Matching fields supply their values. Other optional inputs stay empty even with a default.

## Repeat on a cron

**Check the row count first.** A tick can start a run for every eligible row, with no limit. **Run now** has the same effect.

```yaml
runs:
  onSchedule: "0 9 * * *"
  skipUnchanged: true
```

Druks reads this as 09:00 daily in the installation time zone. `skipUnchanged` requires a single `repository` field on the record. Without a record, each tick starts once, unless [an earlier run has not finished](/build/yaml/overlap). With a record, it checks rows in ID order. The default account starts runs unless a row holds a sign-in. Then the row owner starts it.

- An empty `needs` value skips the row. An account refusal adds `workflow.not_started` to the feed. A waiting run on that row can satisfy a start.
- `skipUnchanged` compares the default branch head with the last completed run’s [pinned commit](/build/yaml/repository) for that workflow and row. It skips only a known match. A missing repository, failed lookup or new repository still starts a run.
- Failed or canceled runs save no commit. Stopping at `ask` counts as completion.

Druks selects rows in one checkpoint, then records each start separately. If selection fails, no run starts. Use [Schedules](/use/schedules) to inspect the latest counts, pause the cron or override it. Check the log for a failed tick.

## Run once at a field’s time

```yaml
records:
  - name: Peer
    fields:
      - {name: repo, type: text, key: true}
      - {name: due, type: time, editable: true}
workflows:
  - name: remind_peer
    record: Peer
    runs:
      onSchedule: due
    steps:
      - {name: review, ask: [repo]}
```

Supply the due time with a time zone. A new time moves the start. Clearing the field or removing the row cancels it. These starts have no pause control.

Druks uses the account that first wrote that time. It checks `needs` and account access at execution. A refusal adds `workflow.not_started` to the feed.

A time already past when written starts nothing. A pending start missed during downtime runs on recovery. At startup Druks also registers future times without a pending start, using the sign-in owner or default account.
