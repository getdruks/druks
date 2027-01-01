---
title: "Extend an App file with Python"
---

In the [refund app](/build/first-app), anyone with access can approve. Replace that review with an API request to [one person](/build/python/gates#choose-the-approver). This example sends nothing to the customer.

## Prepare the app

In `refunds.yaml`, add `python: refund_reviews` below `name: refunds`. Remove the `approval` field, the `ask` step and the prompt line with `workflow.note`. Replace the `write` step to keep the [Activity tab](/build/yaml/activity).

```yaml
- name: write
  instruction: draft
  announce: "Draft ready for review."
```

## Name the reviewer

Create a separate package for this App file.

```bash
uv init --lib --vcs none --python 3.11 refund-reviews
cd refund-reviews
```

The App file registers the app and supplies `refund_reviews.manifest`. Omit the `druks.apps` entry point.

In `src/refund_reviews/workflows.py`, replace `jo` with the reviewer’s username. Use `operator` on a [default local installation](/operate/identity). To test two accounts, use a server where both have [app access](/operate/teams).

```python
from druks.workflows import Workflow

from .manifest import Refund


class ReviewDraft(Workflow):
    subject = Refund

    async def run_multistep(self, draft: str) -> None:
        decision = await self.review(context=draft, approver="jo")

        if decision.action == "approve":
            await self.announce("refund.approved", summary="Refund reply approved.")
```

## Add the review route

In `src/refund_reviews/routes.py`, add a [route](/build/python/routes) that submits the current draft.

```python
from fastapi import APIRouter, HTTPException

from .manifest import Refund
from .workflows import ReviewDraft

router = APIRouter()


@router.post("/reviews/{refund_id}", status_code=202)
async def request_review(refund_id: int) -> str:
    refund = await Refund.get(id=refund_id)
    draft = refund.read_value("reply")

    if not draft:
        raise HTTPException(409, "Wait for a draft before requesting review.")

    return await ReviewDraft.start(subject=refund, draft=draft)
```

## Test a decision

1. From `refund-reviews/`, [build the image](/operate/overrides#package-the-app) and [install the App file](/operate/install-files#on-your-computer-or-server).
2. Add a refund. With [Zendesk intake](/recipes/zendesk-watch-new-tickets), create a test ticket after the first poll instead. Wait for the draft.
3. Look up the [refund row ID](/build/yaml/queries#list-rows). For row `7`, send `POST /api/apps/refunds/reviews/7` with [your token](/connect/tokens). Expect a run ID.
4. As the reviewer, open the refund. Select **Approve** and look for “Refund reply approved.” in **Activity**. **Request changes** ends the run without approval.

**Changed the draft?** A [second request](/build/python/start) returns the active review’s ID. Have the reviewer request changes first. Submit the new draft and check for a new run ID.

For delivery, call an [`@step` method](/build/python/workflows) with `draft` in the approval branch. Check [Zendesk](/clients/zendesk) for a previous reply before retrying.
