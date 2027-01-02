# Dashboard routing

Keep raw paths and queries in the work context. Wouter’s public location
hooks decode URI escapes. Read raw router values and decode each subject
component once. Let `subjectApi` encode the HTTP path. Replace a slug only
on the visible owner page and retain the query and hash.

Inbox opens at `/` without a column. Studio opens Agents at `/agents` and lists
Workflows, Schedules and Browsers. Admins also get Watchers and Map.
Activity opens `/events`. Its column includes Usage. Mark Activity on a run page.
The person’s tile opens Preferences at `/settings/personal`. Chat lists conversations.
App columns use text labels without icons.

## Open the right decision

An app's `subjectPath(subject, target?)` returns its own destination. For
an open Inbox question, `target` carries `run` and `parkedAt`. A completed
question opens the row without `parkedAt`. Build the
query with `targetQuery` from the registry. The owner selects that run and
passes `parkedAt` to `GateControls`. If the current round is different,
`GateControls` shows a stale-link message. If a newer run replaced the run of the
question, `GateControls` says so. After an answer, `GateControls` removes
`parkedAt` from the URL.

Return `undefined` for the run page fallback. An external request opens only
its supplied HTTP(S) URL. Python pages declare a [subject route](../docs/build/ui/routes.md).
The shell reads `PageEntry.subjectType` and fills the ID. Without a declaration
it opens the generic subject page. Standalone apps handle their own run links.

## Keep navigation current

| Screen | Source and refresh |
| --- | --- |
| Dock and column | Share `/api/inbox/waiting` every 30 seconds in an active window. `total` counts workflow questions, web chat questions, proposed lessons and login notices for Inbox. Use `byApp` for app tiles and `byPage` for [page badges](../docs/build/yaml/navigation.md). Refresh pages with `isRefreshedWithDock` or a question card on each response. |
| [Inbox](../docs/use/inbox.md) | Refresh `/api/inbox/needs-you` and `/api/inbox/updates` every 30 seconds and on focus. Count each separately. Refresh the list and dock count after a lesson decision. For `/api/inbox/done`, pass the last item’s `doneAt` and `id` as `before` and `before_id`. |
| Activity | Keep filters and selection in `/events`. Apply the same filters to history and stream. Resolve owner links with `/api/events/{seq}/destinations`. |
| Workflows | Map at `/map` reads `/api/workflows/map`. Use `/api/workflows/events` for triggers. Steps and YAML edit one document. |
| Watchers | `/watchers` reads `/api/workflows/watchers`. Pause and Resume use `PATCH /api/settings/apps` and refresh the table and open dialog. |
| Browsers | Use `/browsers/recordings`. Keep one URL for live view and replay. |

Generated [app pages](../docs/build/yaml/navigation.md) that need the dock
refresh include Overview, calendar, chart and timeline views. Also refresh
tables with more than 100 rows, lists and views with app metrics, and
pages that show calculated fields or the state of a child row.

The dock starts with no app pins and shows the first five available [pins](../docs/operate/settings-api.md).
Unpinned active apps get a temporary tile. Two or more app links open a
column. Below 650 px the drawer replaces the column. Escape restores focus
to the button.

## Chat

Route `/` to setup until the account has a model. Keep the Chat tile linked to setup until the last step.
Refresh `/api/auth/me` every ten seconds and after setup snapshots.
`/chat?agent=:id` opens the newest default web chat or `/chat/new?agent=:id`.

The owner-only WebSocket carries ACP events. Poll active runs and statuses
every two seconds because these changes have no stream events. Render
status blocks in the app’s `AppPagesProvider` and suppress duplicate run
lines. Keep replies in view until the reader scrolls up.
