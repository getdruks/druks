---
title: "Save facts in a run journal"
---

Druks keeps a journal of the typed values for each run. Each body-level agent
call and gate reply enters it in call order. Add your values with
`self.journal.add()`. Read them by contract type. In this example `PlanData` and `ImplementationOutput` are agent output types and `ReviewWork` is a gate.

```python
self.journal.filter(PlanData)
self.journal.latest(PlanData)
self.journal.filter(ImplementationOutput, status="success")
self.journal.filter(ReviewWork)
```

- `filter()` returns every entry of the type, oldest first.
- `latest()` returns the newest entry, or `None`.
- A keyword filter tests equality. An entry must match every keyword filter.
- `filter()` with a `Gate` class returns the replies of that gate.

For a frequent lookup, subclass `Journal`. Here `FindingData` is an agent output type. Set `journal_class = SweepJournal` on the workflow.

```python
class SweepJournal(Journal):
    @property
    def findings(self) -> list[FindingData]:
        return self.filter(FindingData)
```

## Replay

Recovery rebuilds the journal as the workflow body runs again. Druks reuses results from completed checkpoints.

- Druks journals only body-level calls. An agent call inside a `@step` never
  enters the journal. Neither does a call in a `run()` body, which is one big
  step. Keep that state in local variables.
- Never mutate body-held state inside a `@step`. DBOS skips a completed step
  on replay. The write then disappears.
