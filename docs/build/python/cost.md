---
title: "Read run cost and duration"
---

Use these methods inside `run_multistep()`.

```python
cost = await self.get_cost()
duration = await self.get_duration()
```

- `get_cost()` sums the recorded agent call costs in US dollars. A call without a recorded cost adds zero. Inside `run()` or a `@step`, this read shares the caller’s checkpoint.
- `get_duration()` returns a `timedelta` for completed steps and agent calls. It includes work reused on retry. It excludes unfinished steps, waits at gates, sleep and restart time. Call it outside steps.

Each read in `run_multistep()` creates a checkpoint. Replay returns the original value.
