---
title: "Expose a route or tool"
---

Put FastAPI routers in `routes.py`. Druks adds `/api/apps/<app>` to each prefix and checks the caller’s session or personal access token. Use the caller’s account to restrict results.

This route lists reviews at `GET /api/apps/night_watch/reviews`. Supply your app’s own `Review` model and `ReviewResponse` schema.

```python
from fastapi import APIRouter, Depends

from druks.accounts import Account, current_account

router = APIRouter(prefix="/reviews")

@router.get("", operation_id="list_reviews", tags=["agent"])
async def list_reviews(account: Account = Depends(current_account)) -> list[ReviewResponse]:
    """List reviews for the signed-in account."""
    return await Review.list_for_account(account)
```

HTTP responses use `druks.schemas.Schema`. It serializes snake_case fields as camelCase. Request models use Pydantic.

Druks identifies the caller. To look up someone else, such as a ticket assignee, use the identifier you have.

- Druks account ID from a form — `await Account.get_or_none(id=account_id)`
- Provider identity from an event — `await Account.lookup(authority, subject)`

List operators with `await Account.filter(kind=AccountKind.OPERATOR)`. To link a record to an account, use `relationship(Account)`.

## Expose a tool

Druks prefixes every operation id of an app with the app name. Write the bare
verb. For example, `operation_id="write_note"` in `field_notes` becomes
`field_notes_write_note` in the OpenAPI document. Startup refuses an id that
already starts with the app name. An `Action` names the bare id.

Tag a route with `agent` to create an MCP tool from it. Give the route an
explicit `operation_id`. The tool takes the prefixed name. The docstring
supplies the description. Startup refuses two tools that get one name, such as
`start_x_start_y` in the app `shop` and `start_y` in the app `shop_start_x`.

A `GET` route is read-only. If a write is non-destructive, declare
`x-destructive: false`. If a write is idempotent, declare `x-idempotent: true`.
The safe defaults are destructive and non-idempotent.

To limit a tool to certain settings or connections, add a router dependency. Use an `async def` with no parameters. Raise `ToolNotAvailable` from `druks.api.exceptions` when the requirement fails. Druks checks on each list and each call. It hides unavailable tools and rejects calls to their routes.

## Choose a path

| Format | Use |
| --- | --- |
| `snake_case` | an identity that the platform serves, such as your app name or a subject type |
| `kebab-case` | a resource that you named, such as your route prefixes or your frontend paths |

For example, Software Factory lists pull request subjects under `/api/apps/software_factory/pull_request`. A `POST` to `/api/apps/software_factory/reviews` starts a review.

Druks reserves `pages`, `uploads` and `actions` and matches subject types before custom routes. An app fails to load if a subject name or route conflicts with a reserved path. Check catch-all routes too.
