---
title: "Wait for an event"
---

Use `self.wait()` for an external result such as a bot review. Use a [gate](/build/python/gates) for a person’s decision. Here the [Software Factory](/use/software-factory) build waits for its pull request review.

```python
review = await self.wait("review.completed", label="Waiting for the review")
```

The run stays running. The run page shows the label. Druks sends no
notification and keeps the warm sandbox. When the wait is longer than
`ttl_seconds`, the workflow fails with `WaitTimeout`. Without `ttl_seconds`,
the limit is 14 days, as for a gate.

## Deliver the result

A subscriber answers the wait through the workflow class and the subject. The
facts that it sends are the result of `wait()`:

```python
@subscribe(WorkflowEvent.FINISHED, workflow=PullRequestReview)
async def finished_review_answers_the_build(*, subject: PullRequest, result: dict, **_: object) -> None:
    if item := await WorkItem.get_for_pr(repo=subject.repo, pr_number=subject.number):
        await Build.answer(item, "review.completed", **result)
```

`answer()` goes only to a run that waits on that topic. Other runs get nothing.

A wait can also fail. If the work that the run waits for fails, answer with
`failure`. The wait raises `WaitFailed` with the topic and the reason. The run
fails with it:

```python
@subscribe(WorkflowEvent.FAILED, workflow=PullRequestReview)
async def failed_review_fails_the_build(*, subject: PullRequest, failure: str, **_: object) -> None:
    if item := await WorkItem.get_for_pr(repo=subject.repo, pr_number=subject.number):
        await Build.answer(item, "review.completed", failure=failure)
```

## Check again later

Use `sleep()` to pause for a fixed time or until a signal arrives.

```python
await self.sleep(60, label="Waiting to look again", until="source.changed")
```

The run stays running and shows the label. The sleep releases the warm sandbox,
as a gate park does. The next agent call boots a new one. The sleep ends after
the given seconds, or earlier when `answer()` arrives on `until`. It returns
whether an answer ended it. A failure reply also wakes the run.
