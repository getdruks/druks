# Druks frontend

The frontend is the React 19 dashboard in the Druks backend image. FastAPI
serves the built SPA in production. Vite operates separately during development
and proxies API calls to the backend.

## Commands

From the repository root:

```bash
npm --prefix frontend ci
npm --prefix frontend run dev
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

`build` runs TypeScript project compilation before Vite. `lint` also fails on a
`var()` that names a custom property nothing defines. CI uses Node 22 and runs
lint, tests, and build for every pull request.

## Design Foundation

The Druks design Foundation supplies the design tokens, the control classes
(`druks-button`, `druks-select`, `druks-field`, and others), the logo, and the
icons. A link that looks like a button uses the `druks-button` classes.
`src/foundation/` holds the stylesheet, the logo, and the license, and
`VERSION` names the release. `public/foundation/icons/` holds the icons that
`index.html` and `site.webmanifest` use. Do not edit these files. To update
them, copy the same files from a newer release.

## Ownership

`src/App.tsx` is the platform shell. It owns:

- The dock, the page column, and the All apps list
- Settings
- Inbox, Chat, Activity, Usage, Agents, Workflows, Watchers, Map, Schedules, and Browsers
- Shared routing and fallback behavior.

`src/components/Page.tsx` owns page width, outer spacing, and scrolling. Use
`<Page inset>` for a page with outer spacing. Use the shared `--page-gutter`
for full-width list headers and rows. Page bodies fill the available width.
Individual controls, forms, and prose can limit their width.

`DetailLayout` owns the detail rail and main pane. Its `railWidth` prop sets
the desktop rail width. The shared CSS stacks the panes on narrow screens.
The agent page uses its own columns for independent panels, with the main
content before the right column.

Bundled app UI lives under `src/apps/<name>/`. Its module calls
`registerAppUI()` with routes and an optional home path. A Python-page app
declares navigation links on its backend class. The roster supplies them. An app
that ships its own JavaScript sets `navigation` on the registration, or
`navigationFor` when the links depend on settings.
Import the module one time from `src/apps/index.ts`. The shell finds the
registration and does not hardcode the app name.

The dock links to Inbox, Chat, Activity, Studio, your apps, All apps, and the tile
of the person.
Inbox opens at `/` without a column. Activity opens `/events`.
Its column lists Activity and Usage (`/usage`). Both pages mark the Activity tile.
At `/runs/:id`, Druks marks the Activity tile and the Activity row.
Studio opens Agents at `/agents`. Its column lists Agents, Workflows, Watchers,
Map, Schedules, and Browsers. Only an admin can see and open Watchers
(`/watchers`) and Map (`/map`).
Each page in these two columns has an icon.
The column of an app has no icons. Chat uses its own conversation list.

The dock and the column share one read of `/api/inbox/waiting`. While the
window is active, the dock reads the counts every 30 seconds. If the open page
has `isRefreshedWithDock` or a question card, the shell reads it again with
each new answer. `total` counts your open questions, proposed lessons and
login notices that need action. It includes questions in web chats. The Inbox
tile shows this number. `byApp` gives the count on each app tile.
For an App file, `byPage` gives the counts in the column by page
path. They add up to the tile count. See [The home page of an App
file](../docs/manifest-files.md#the-home-page-of-an-app-file) for the pages
that Druks refreshes in this way, and for how it counts rows and questions.

The dock starts with no pins and one line before **All apps**. It shows the
first five available apps in your saved order between two lines. Use the pin
beside the app name or in **All apps** to add an app at the end or remove it.
An open app without a pin has a temporary tile, even with five pins.
**All apps** lets you search both groups by name. Drag a row in **In your dock**
or use **Move up** and **Move down**. **Other apps** lists the rest in
alphabetical order. Each change saves your order in
[personal settings](../docs/configuration.md#personal-and-installation-settings).
A pin that the dock does not show keeps its place: its app is unavailable, or
five other pins come before it. After a removal, the dock shows the next pin.

An app with two or more navigation links shows them in the column. Other
apps show a link to the app home above the page title. Below 650 px, the
navigation button opens the dock and column in a drawer. Escape closes the
open list or drawer and returns focus to its button.

At `/workflows`, a member sees **Start a workflow**
and an admin sees the table below the page title. The map at `/map` reads
`/api/workflows/map` and links to shared steps at `/workflows/steps/<name>`.
The **Steps** and **YAML** tabs edit the same text. The editor reads events at
`/api/workflows/events`. See [Manifest files](../docs/manifest-files.md).

Watchers reads `/api/workflows/watchers`. Pause and Resume change `schedule_enabled`
through `PATCH /api/settings/apps` and refresh the table and open dialog.
See [A Watcher file](../docs/manifest-files.md#a-watcher-file).

Chat uses `/chat`, `/chat/new`, and `/chat/<id>`. Its conversation list and
thread share the platform shell. Until the first step of Set up Druks is done,
a visit to `/` opens that conversation. Chat in the dock leads to it until
the last step is done. `/api/auth/me` gives the steps. The shell reads it
again every ten seconds while a step is left, and the thread reads it again
after each snapshot of Set up Druks. The thread receives ACP events through an
owner-only WebSocket. Its reducer uses the ACP SDK types. The thread reads the
conversation's active runs again every two seconds, because a run's state
sends no events. A run's report sends none either, so the thread also reads the
conversation's run statuses again every two seconds. Each status draws its blocks
with `Blocks` under the `AppPagesProvider` of its app. An active run that shows a
status gets no line of its own. `use-stick-to-bottom` keeps streamed replies
visible until the operator scrolls up. See the [Chat guide](../docs/chat.md) for
message states and recovery limits.

The tile of the person and `/settings` open Preferences at `/settings/personal`.
The tile shows the part of `account.username` before `@`, from `/api/auth/me`, and a
ring marks it on each Settings page.
The column shows the search and the [settings groups](../docs/configuration.md#personal-and-installation-settings).
Preferences saves account choices through `/api/settings/personal`. It reads
`/api/notifications/channels` only when `/api/services` lists Slack as connected.
The shell applies **Screen** at once and keeps the choice in browser storage.
`/settings/instructions` edits shared execution defaults through `/api/settings`.
The preferences provider uses the personal endpoint for timestamp display and theme
selection. Preferences does not depend on execution catalogs. All accounts
use the shared execution defaults in Instructions and the app instruction overrides. Search
matches section names and app field labels. Preferences and Instructions
retain separate drafts across settings pages. Save changes applies only the current page.
Leaving Settings offers Save, Discard, and Stay. Save applies each dirty page;
a failed request keeps the operator on that page with its draft. Resource
actions, such as connecting a provider or minting an API token, apply at once.
The work page stays mounted while Settings is open, so the Back button of the browser
returns to it as the person left it.

Connections lists the services in groups. Its `service` query parameter opens the
page of one service, and `view=connect` opens the setup of that service.

Browsers lists profiles at `/browsers` and recordings at `/browsers/recordings`.
Each recording has one address for its live screen and its player. See
[Browser](../docs/chat.md#browser) for permissions and retention.

App settings use `/apps/<name>/settings` in the work context. A gear beside the
app name opens this route for an admin. Settings search also links to app settings.
Options, Instructions, and Bots appear only when the app declares those controls. These
sections share one app draft. Leaving the app form offers Save, Discard, and
Stay. An App file also has a read-only Details tab for an admin at
`/apps/<name>/settings/details`. The gear of an App file opens this tab, and it
is the first tab. The row of tabs shows only if the app has other controls.
A Python app without controls has no Settings destination. Backend app schemas
supply these forms without a frontend module. Schedule controls use the
existing workflow overrides. Channels at `/apps/<name>/settings/channels` appears
only when the app declares a Bot. It links the Bot's WhatsApp numbers and opens
one-time codes. While the Voice card is connected, a public Bot's tab also links
Twilio numbers and shows their calls. Chat's Channels tab links Chat's private
numbers, and the Chat page links to that tab.

Schedules at `/schedules` lists each thing that runs at a set time, by the day of
its next run: the schedules of workflows, and the person's schedules with agents and
reminders from `GET /api/dashboard/schedules`. Watchers stay off this page.
The agent page and Schedules share `ScheduleWindow`. **New schedule** sends the task,
list, time, and destination to `POST /api/agents/{id}/schedules`. The window shows
the task and its items or the editable inputs of each tool call. It changes the time and the days,
pauses, runs now, or deletes, when the person can. The schedule of a workflow saves
through `PATCH /api/settings/apps`, an agent schedule through `PUT /api/schedules/{id}`,
and a reminder through `PATCH /api/chat/reminders/{reminder_id}`. A failed save keeps
the window open with its error. Both pages read the schedules again after a save. A workflow
change also refreshes the app settings.

Each time shows in the timezone of its schedule, which the window names. For an agent
schedule, the window shows the newest result of its items. For the schedule of a workflow,
it shows the newest DBOS invocation, including a dispatch tick, and the rows
that the tick of a workflow on a record started and did not start. These records exclude
downstream runs. Run now calls `POST /api/dashboard/schedules/{kind}/run` and works
while a schedule is paused.

The Agents page at `/agents` shows one table of the agents you can use.
It starts on **All**. **Yours** and **From coworkers** filter the table by owner.
Search matches names and descriptions and updates all three counts.
Each row shows the owner and opens the agent page.
An agent with a `parentId` is inside the row of its parent. The arrow of that row opens it.
The row menu offers Duplicate to everyone who can see the agent.
It also offers Edit and Delete to its owner or an admin.
At phone width, rows stack and names wrap.

One `/api/agents` read supplies the rows, their owners, model labels, private-agent
payers, Slack channel names, and weekly activity. The server groups the activity
and cost reads by agent. The read returns no conversation content or participant list.
A missing payer or Slack connection does not block the list. See
[Talk to an agent](../docs/chat.md#talk-to-an-agent) for access and activity rules.

New agent at
`/agents/new` and Edit at `/agents/:id/edit` share `AgentEditorPage`.
**Agent**, **Skills and services**, and **Channels** share one form and one Save
bar. The `tab` parameter selects `agent` (the default), `skills`, or `channels`.
The title shows the access of the draft. Try it stays beside each tab.
The browser draft is keyed by account and agent. A copy has a separate draft keyed
by its source agent. A draft expires when its source changes. A later read of the
source that changes only its activity, or that fails, keeps the open editor. Only an
admin changes an agent's owner.

The model picker groups choices by harness and keeps both the harness and
model. Settings keeps its provider groups. `/api/agents/billing` resolves the
payer with the same configuration as execution. For an admin, `/api/agents/rooms`
lists the Slack channels and the agent that answers in each one. The editor also
reads the WhatsApp numbers of public Bots and the free phone numbers from
`GET /api/chat/services/twilio/numbers/unlinked`. **Phone** offers the agent's
own number and the free numbers. Save sends `connectionId` to keep the number
or `sid` to link a free one. The Save bar shows a refusal from Twilio.
For WhatsApp and Phone, an admin chooses the
[apps a guest can use](../docs/chat.md#apps-a-guest-can-use).
`GET /api/agents/guest-apps` lists their names and titles. The dialog reads
their descriptions from app settings. The agent read gives the address,
instructions and selected app names (`guestApps`) of each channel to the owner
too. A channel that waits for its address has `name: null`. Its row says
**Needs a number** or **Needs a Slack channel**. An admin can select one
in the channel dialog. Save sends the full `channels` list, including channels
that still wait for an address. The form disables Only you while the list
has a channel. Try it uses no channels. The skill dialog reads
`api.skillCollections`. Its choices are the skills enabled in Settings → Skills.

When an agent changes from Everyone to Only you, `/api/agents/:id/usage`
lists the affected schedules and one entry per conversation. A conversation
under a number's account has `account: null`. It counts in the delete dialog
and adds no coworker to the access warning. The read gives no conversation
ids or titles. The delete dialog uses the same read, with live run
counts. Duplicate opens `/agents/new?duplicate=:id`. See
[Talk to an agent](../docs/chat.md#talk-to-an-agent) for access, billing,
drafts, and what Save changes.

`AgentPreview` beside the editor reuses Chat's `ConversationThread`. It reads the
stored preview with `GET /api/agents/previews/:agentId`, which takes no query, and
sends the form with `POST` to the same path. Edit uses the agent's id. New and Copy
have no id until the first send or Start over, which posts to `/api/agents/previews`.
The reply's `agentId` is the draft's id. The browser keeps it with the draft, and
skips the read while it has none. Create and Discard delete the New preview and
release its sandbox. Start over keeps the draft and its sandbox. The panel reads from the form whether the viewer
can talk to the draft, with `canTalkToAgent`. The read refuses only a stored preview
that the account can no longer use, and gives the reason.
Preview snapshots stay out of the Chat list cache. The thread combines recorded
turn cost with live cost events, then replaces each live cost when the turn ends.
See [Try the draft](../docs/chat.md#try-the-draft) for access and tool limits.

An agent's name opens its page at `/agents/:id`. One agent read supplies its header,
activity, and Setup. A failed refresh of that read keeps the page and shows a message.
A 404 removes the page. Waiting runs (`/waiting`), chats (`/conversations`), schedules
(`/schedules`), and lessons (`/lessons`) have independent reads. Each schedule includes the latest visible
result per row. Opening a row reads `GET /api/schedules/{id}/runs` with its row
number and a `before` cursor for older results. Each page holds up to five results.
The waiting read has no page limit. Both it and the Inbox use
`Run.needs_answer_from`. Schedule switches use `PATCH /api/schedules/:id` with
`isEnabled`; their read gets the state from DBOS. Create opens `?created=1`, which
the page removes from history after it reads the success state.
For `/chat?agent=:id`, `ChatPage` waits for the list and replaces the URL with the
newest default web chat for that agent. With no such chat, it opens
`/chat/new?agent=:id`, the same link as **New chat**.
See [The agent page](../docs/chat.md#the-agent-page) for behavior and access rules.

Normal interface text uses IBM Plex Sans at 15 px. Technical values use
IBM Plex Mono. Phone inputs use at least 16 px.

Backend and frontend app discovery are intentionally separate:

- Python entry points load an installed backend app at runtime.
- Vite compiles React app modules into the SPA at build time.

An installed Python distribution cannot put JavaScript into an existing
dashboard build. A backend-only app can still use the platform API, settings,
events, generic subject read-side, and declared Python pages. Custom React
pages require a dashboard build that contains the UI module.

A separate app package can ship a built ES module in `<package>/dist/`. This
module exposes `mount(el, ctx)`. Druks serves the module under `/app/<name>`.
The shell imports and mounts it beside the dock. An import map (`src/runtime/`)
supplies one shared React instance. See the app-author guide.

## Inbox and owner links

The [Inbox](../docs/concepts.md#inbox) reads open questions, proposed lessons
and login notices from `/api/inbox/needs-you` every 30 seconds and on window
focus. The tab counts the items in that list. The dock uses the total from
`/api/inbox/waiting`.
A workflow answer, a reply to a chat question, a lesson decision, a provider
sign-in or a browser profile save refreshes both reads. The page uses the reason,
login label and expiry or profile id to show the action for a notice. An unread login
notice or an unread `gate.parked` notice for the account and the same
question time gives the item a dot. Opening the item calls
`POST /api/notifications/{notification_id}/read` for that notice.

**Updates** reads `/api/inbox/updates` at the same interval. Its count
is independent of the dock. A failure, a usage limit or a failed skill sync
uses the same read operation for its own notice. A failure card reads
`/api/runs/{run}/events` and uses the retry control of the row.

**Done** reads `/api/inbox/done` while the tab is open. The next page
uses the last item's `doneAt` and `id` as `before` and `before_id`. Druks
matches each answer to its question by workflow id and question time.
The card shows the saved question and links to the row without `parkedAt`.

Each open workflow question opens `GateControls` for its own workflow and
`askedAt` time. The card uses the same app pages and operations as the row.
After an answer, the shell shows the message from Druks and opens the next
question. A question that leaves the list without an answer from the person
stays open with its draft. Chat questions link to their conversations.

An app's `subjectPath(subject, target?)` returns its own destination. For
an open question, `target` carries `run` and `parkedAt`. Build the query with
`targetQuery` from the registry. The owner selects that workflow and
passes `parkedAt` to `GateControls`. If the current round is different,
`GateControls` shows a stale-link message. After an answer, `GateControls`
removes `parkedAt` from the URL.

If the app has no destination, return `undefined`. The Inbox then links
to the workflow page at `/runs/<id>`.

Python apps can select a decision page with
[`@ui.page(..., subject=...)`](../docs/druks-ui.md#declare-pages).
The roster exposes this declaration as `PageEntry.subjectType`. The shell fills
the route parameter and keeps the exact target. Without this declaration, the
generic subject page opens. An app's standalone JavaScript frontend supplies
its own navigation to a specific run.

Keep raw paths and queries in the retained work context. Wouter's public
`useLocation` and `useSearch` decode URI escapes. Subject pages read the raw
router hooks, decode each subject component once, and let `subjectApi` encode
the HTTP path. Canonical slug replacement preserves the raw query and hash
and only runs while the owner page is visible.

## Activity

Activity at `/events` keeps its filters and selection in the URL. History and the
live stream use the same filters. `/api/events/topics` returns app-owned topic
choices. A type choice applies both its app and topic. Day filters use the
operator timezone. The detail panel reads `/api/events/{seq}/destinations` to
show which recorded work, run, and saved result still exist. Its owner links use
the `subjectPath` target described above.

## API and live data

Shared requests use `src/api/client.ts`. The Activity feed and transcript
components consume server-sent events. Standard HTTP queries supply the initial
state. Keep API field names aligned with the camelCase `Schema` output from the
backend.

If a backend response contract changes, update the TypeScript type, consumer,
and focused frontend test in the same change. The `types:openapi` script is
experimental and requires an active server. The repository does not contain
generated OpenAPI types.

## Development topology

Use [the development guide](../docs/development.md) to start Postgres, Redis,
the backend, and Vite. To examine production-like static assets, run
`npm --prefix frontend run build`. Then start the backend. The server serves the
repository-root `dist/` directory when it exists.
