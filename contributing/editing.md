# Save dashboard changes

## Settings

Keep the dock visible at `/settings/<section>`. Put search and sections in
the column. Keep separate drafts for personal and shared [settings](../docs/operate/settings-api.md).
**Save changes** applies the current page. On exit offer **Save**, **Discard**
or **Stay**. Save each dirty page and stop at the first failure with its
draft intact. Provider connections and token creation apply immediately.
Store **Screen** immediately in the browser. Show **Notifications** only when Slack is connected.
Keep the previous work page mounted and restore its URL on exit.

Admin forms at `/apps/<name>/settings` use the backend schema. Options,
Instructions and Bots share one app draft. Show Channels only for a Bot.
The gear of an App file opens its read-only Details page at
`/apps/<name>/settings/details`. Put Details first. Show tabs only if the
app has other controls. Omit settings for Python apps without controls. In Connections, `service` selects a service and `view=connect` opens setup.

## Schedules

Agents and Schedules share `ScheduleWindow`. Read
`GET /api/dashboard/schedules` and show each schedule in its own timezone.
A failed save keeps the window open. On success refresh the schedules and,
for a workflow change, app settings. For an invocation with `earlierRun`, show
**Skipped** and link to that run, which had not finished.

| Change | Request |
| --- | --- |
| Workflow override | `PATCH /api/settings/apps` |
| New agent schedule | `POST /api/agents/{id}/schedules` |
| Edit agent schedule | `PUT /api/schedules/{id}` |
| Change enabled state | `PATCH /api/schedules/{id}` with `isEnabled` |
| Reminder | `PATCH /api/apps/chat/reminders/{reminder_id}` |
| Run now on a workflow schedule | `POST /api/dashboard/schedules/{kind}/run` |

For a scheduled task from a saved agent, read results with `GET /api/schedules/{id}/runs`, the row number and a
`before` cursor. Each page holds up to five results.

## Agents

`AgentEditorPage` shares a draft across `tab=agent`, `skills` and `channels`. Key it by account and agent. Copies use the source agent ID. On reopen, read the current agent and apply only edited fields. Send those fields with `PATCH /api/agents/{id}`. Use `/api/agents/billing` for the payer and `/api/agents/{id}/usage` for the effect of a visibility change or deletion.

When channels change, send the full `channels` list, including any without an address. Each entry has a `source`, `instructions` and at most one address. Use `guestApps` only for WhatsApp and Phone. Read the choices from `GET /api/agents/guest-apps`.

| Channel | Address |
| --- | --- |
| Slack | `roomId` from `/api/agents/rooms` |
| WhatsApp | `connectionId` of a public Bot’s number |
| Phone | `connectionId` to keep the current number or `sid` from `/api/apps/chat/services/twilio/numbers/unlinked` |

`AgentPreview` reuses `ConversationThread`. Store the preview ID with the
draft. Create it with `POST /api/agents/previews`. Read or submit later
turns at `/api/agents/previews/:agentId`. Keep previews out of Chat’s list
cache. Replace live costs with recorded costs when a turn ends. See
[preview permissions](../docs/use/preview.md).
