---
title: "Choose a step operation"
sidebarTitle: "Step operations"
---

| Operation | Purpose |
| --- | --- |
| [run](/build/yaml/scripts) | Run a shell or Python script |
| [instruction](/build/yaml/instructions) | Ask an agent for an answer |
| `uses` | [Reuse a step](/build/yaml/step) or [call a workflow once or per item](/build/yaml/uses) |
| [call](/build/yaml/call) | Call a service client |
| [ask](/build/yaml/approval) | Ask a person for a decision |
| `fail` | End the run with an error |
| [`remove`](/build/yaml/records#remove-rows) | Remove rows that match `where` |
| Outputs only | Supply a `value` for every output |

To show a result on the row, [add an Activity message](/build/yaml/activity).

Choose one operation per step. Only `run` takes `shell`. Only `call` takes `with`. Do not give `ask`, `uses`, `fail` or `remove` an `outputs` list.

## Skip or fail a step

Druks checks `needs` before `when`. It looks for a workflow value first, then a record field. A path such as `product.profile` follows one record link. A link input alone contains only the key.

Missing values, empty text, empty lists and `false` skip the step. Zero counts as a value. Runs always supply `started_at` and `since`. A [revision](/build/yaml/revisions) also supplies `note`.

If `when` evaluates to `false`, Druks also skips the step. A skipped step starts no sandbox. During a revision, it [clears its previous outputs](/build/yaml/revisions#what-survives-a-revision). The feed shows **Step skipped**. Later templates read an empty value and script input omits the key.

Use [templates](/build/yaml/templates) for conditions and messages. Use `fail` to stop the run with a reason. [Test the condition with sample data](/build/test-step).

```yaml
steps:
  - name: check_expiry
    needs: [expires_at]
    when: "{{ record.expires_at < now }}"
    fail: "The file '{{ record.title }}' expired. Upload it again."
```

## Repeat a step

Use `repeat` on a `call` or `run` step to check whether an answer is ready.
Here the script in the repository prints the state of a build as JSON.

```yaml
steps:
  - name: check_build
    run: ./build-state
    outputs:
      - {name: state, type: text}
    repeat:
      until: "{{ workflow.state != 'QUEUE' }}"
      every: 30
      times: 16
```

Druks checks the entry conditions once. Each attempt writes its outputs before testing `until`. A false result releases the sandbox for `every` seconds. The next attempt sees the previous outputs and a new `now`.

Use at least one second and two attempts, including the first. A script or client error fails immediately. Exhausting the attempts also fails the run.
