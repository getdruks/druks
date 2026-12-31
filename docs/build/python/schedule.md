---
title: "Schedule workflows"
---

Set `every = "0 6 * * *"` on a workflow class to run it daily at 06:00 in the installation time zone.

Without a custom `dispatch()`, Druks starts a run with no subject or inputs. Give every body parameter a default.

## Schedule work for a subject

Define a `dispatch()` class method to find the [subject](/build/python/subjects) and start the run. Druks calls it without arguments. Give any parameters defaults.

This example assumes a stored `Repository` with a unique `full_name` and an app function called `scan`.

```python
class CheckSite(Workflow):
    subject = Repository
    every = "0 */4 * * *"

    @classmethod
    async def dispatch(cls) -> str:
        repository = await Repository.get(full_name="acme/site")
        return await cls.start(subject=repository)

    async def run(self) -> None:
        repository = await self.subject
        await scan(repository.full_name)
```

An operator can change or pause a declared schedule in [Schedules](/use/schedules) or app settings. To add a schedule to an unscheduled workflow, declare `every` in code.
