---
title: "Start on an event"
---

Use `runs.onEvent` to start work on a webhook or watcher event. To write a record first, see [Save an event](/build/yaml/save-event).

```yaml
workflows:
  - name: review_site
    record: Peer
    runs:
      onEvent:
        github.repo_pushed:
          when: "{{ event.to_default_branch }}"
          subject: "{{ event.repo }}"
    steps:
      - {name: review, ask: [repo]}
  - name: note_push
    runs:
      onEvent:
        github.repo_pushed:
          inputs:
            repository: "{{ event.repo }}"
    inputs:
      - {name: repository, type: text}
    steps:
      - name: note
        outputs:
          - {name: summary, type: text, value: "Push to {{ workflow.repository }}"}
```

The first workflow assumes a `Peer` record with a `repo` key. The second runs without a record.

## Filter events

Druks drops events with `author_can_write: false` or `is_fork: true` before evaluating `when`. It also ignores `author_is_bot: true` unless you opt in for that event.

```yaml
runs:
  onEvent:
    github.pr_review_submitted:
      includeBots: true
      when: "{{ event.action == 'approve' }}"
```

**Prevent loops.** A reply can trigger its own workflow. Push and label events can lack a bot flag. Limit the event with `when`. Static checks cannot detect a cycle through events.

Events without author flags bypass those filters. For example, anyone with issue access can trigger a GitHub ticket event. Restrict the app to a team if needed.

## Match a row

Templates can read `event`, `now`, `duration` and `time`. Use `subject` for a key or omit it to match the event field with the key name. A missing or invalid key matches no rows. A nested key can match several parents. Druks starts a run for each matching row in ID order.

A row keyed by a sign-in cannot use `onEvent`. Use a [workflow without a record](/build/yaml/sign-in-events).

## Map inputs

Use `inputs` under the event to map an input to a template. An `agent` input needs an explicit mapping to a public agent slug. Other inputs take event fields with matching names. Missing fields and empty values leave the input unset. Druks applies [template types](/build/yaml/templates), ignores input defaults and checks `needs`.

An input that matches a record field reads the row. Use [`saves`](/build/yaml/save-event) to write event values to the row. The event’s `inputs` mapping has no effect on `onRecordAdd`.

## Choose who runs the workflow

By default, the event sender starts the run. If the delivery names nobody, Druks uses the default account. If the named person has no account, team-restricted apps refuse the start. Unrestricted apps and Workflow files use the default account.

For a webhook, use `actor` to run as a person identified by the provider. This fragment starts a run for each [requested reviewer](/events/github#pull-requests) when a pull request becomes ready.

```yaml
runs:
  onEvent:
    github.pr_ready_for_review:
      actor: "{{ event.requested_reviewer_ids }}"
```

Supply one provider user ID or a list of IDs, as text or integers. Druks matches each ID to a sign-in for that service. It starts the workflow with that person’s sign-ins and [browser permissions](/use/workflow-browser). A missing value, `null` or `[]` starts nothing. A missing account prevents that person’s run. There is no fallback to the default account.

Only webhook events in `runs.onEvent` accept `actor`. To change the sign-in for one step, use a [step actor](/build/yaml/as-user).

## Delivery

Without a record, each start runs immediately. On a row, starts run in order. An event with its own inputs queues a separate run. Without them it can join a waiting run. With `actor`, it can join only a run for the same account.

A false filter or absent row leaves no entry. If the inputs, account or requirements prevent a start, see `workflow.not_started` on the row or the server log for a standalone workflow.

For a webhook, Druks answers the provider and then starts the runs in the `worker`, all in one transaction. If a start or a Python subscriber of the same event fails, Druks rolls them all back and [tries again](/build/python/events#when-subscribers-run). A duplicate delivery key starts nothing, unless the first delivery [failed for good](/fix/webhooks#a-subscriber-fails). See [watcher delivery](/build/yaml/watcher) for polling.

If a Python subscriber refuses the caller, Druks rolls back the runs and the feed entries of the event and does not try again.
