---
title: "Announce a domain event"
---

Announce an outcome your app owns from `run_multistep()`, outside a step. Here `findings` comes from the [run journal](/build/python/journal).

```python
await self.announce("sweep.finished", findings=len(self.journal.findings))
```

Druks records the event in one checkpoint. It notifies subscribers in a second
checkpoint. A subscriber retry cannot add the completed event again.

## Announce a change on a subject

Save the change and its event together. Inside a step, wrap the call to `publish()` in [an atomic block](/build/python/transactions).

```python
from sqlalchemy.orm import Mapped

from druks.db import StoredSubject

class Report(StoredSubject):
    published_url: Mapped[str | None]

    async def publish(self, url: str) -> None:
        if self.published_url != url:
            self.published_url = url
            await self.save()
            await self.announce("report.published", url=url)
```

`Subject` and `StoredSubject` both supply `announce()`. Druks gets the owner from
the registered app package. The call records the subject identity, its current
key, its optional summary title, and the supplied facts. It then [publishes the
signal](#when-subscribers-run).

The change and its event commit together. In a run, a subscriber failure rolls both back. In a request, the subscribers run after the commit.

The app must prevent duplicate domain changes on webhook redelivery.

Authors supply no app ID, run ID, timestamp, or session. Frontend code owns the
wording.

## Activity facts and signals

Use announcements for facts that the app owns.
Use an instruction output's `to_artifact()` and `to_event()` for a saved result.
Do not announce that same result again from a completion subscriber. Field Notes
records `gist.prepared` for each gist that its agent prepares. It announces
`note.gist_approved` when the operator approves a gist.

Druks records these workflow facts without app calls:

- Accepted work: a new subject run entered the queue. A deduplicated start adds
  no second row.
- Input requested: the workflow stopped at a gate. The record holds the gate and
  the request time for that round.
- Response received: the concrete gate validated a reply. This does not mean
  that the domain accepted the reply's proposal. The workflow decides that.
- Run finished: the run ended.
- Run failed: the run ended with a terminal failure. Routine running signals
  remain available to subscribers but do not enter Activity.
- Run cancelled: an operator cancelled the run through the cancel route. Domain
  cleanup that cancels a run records no row and announces no owner outcome.

An external owner can announce an outcome after the run stops. When the owner
reports that outcome, record it. Do not infer it from the run state.

Each Activity row keeps the subject's name as Druks recorded it. `start()` stores
`str(subject)` in the workflow attributes. Admission, transitions, workflow
announcements, output artifacts, and operator cancellation use that run's
recorded name. A rename during the run applies to the next run. A subject
announcement records the subject's name when it records the event.

Druks reserves `payload.run`, `payload.kind` and `payload.is_feed_only`. Using any of these fact names raises `WorkflowError`. Druks uses the last flag for events that appear only in the feed, such as a skipped step or the `changes.requested` summary. [Subject activity](/build/ui/activity) shows the reviewer’s decision once.

A later rename or deletion does not change
history. Search matches a literal, case-insensitive part of the recorded key or
title. It does not search current subjects, failure text, or artifacts.

The feed exposes one `payload` dictionary with the stored fact names, including
app-owned facts. The envelope supplies `id`, `seq`, `at`, `topic`, `app`,
`subjectApp`, `subjectType`, `subjectId`, and `subjectKey`. `app` recorded the
event. `subjectApp` defines the subject. They differ when a workflow runs on a
subject of another app. The dashboard supplies readable activity labels. For
example, it shows `gist.prepared` as "Gist prepared". Keep UI wording out of the
event identity.

A gate request and its reply retain the same run, gate, and request-time
identity. A result retains its artifact identity. These references describe the
recorded occurrence even when the current subject, run, or file is unavailable.

## Subscribe to a signal

Filter events on the subscription. Your app supplies the `notify` function.

```python
from druks.signals import subscribe
from druks.workflows import WorkflowEvent

@subscribe(WorkflowEvent.FINISHED, subject=Repository)
async def on_sweep_finished(*, subject: Repository, **_: object) -> None:
    await notify(subject.full_name)
```

`subject=Repository` selects each workflow for a repository. `workflow=Sweep`
selects one workflow and its declared subject. Do not use both filters together.
The subscriber body receives its subject with either filter.

## When subscribers run

The code that publishes decides.

| Published by | Subscribers run | A subscriber raises |
| --- | --- | --- |
| A route, a webhook or a command | In the `worker`, after the transaction commits | Druks rolls back what the subscribers wrote and started, and tries again after 2, 4, 8 and 16 seconds. Then it [drops the signal](/fix/webhooks#a-subscriber-fails) |
| A run, a task or another subscriber | At once, before `publish()` returns | The error reaches the publisher |

Signals of one request run one at a time, in order. Signals of different requests run side by side, up to [half of the connection pool](/operate/environment). A signal that waits for its next try keeps its place. A rollback of the request sends nothing.

Publish JSON values: text, numbers, booleans, `None`, lists and dicts. Any other value raises `SignalNotJson`. A [webhook event](/build/python/webhooks#register-events) checks each field against its declared type when you publish it, and a subscriber gets the field in that type, such as `datetime`.

Druks can run a subscriber again after an interruption. Make each reaction safe to repeat.
