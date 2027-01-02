---
title: "Review a phone call"
---

Each [linked number](/services/calls) belongs to an agent or an app. Use a signed-in operator account. Chat and personal access tokens cannot show calls.

- **Agent number** — While the channel belongs to the agent, anyone who can see that agent can read its calls through the API. Use the channel’s `connectionId` as `number_id` in `GET /api/apps/chat/services/twilio/numbers/{number_id}/calls`. Append `/{call_id}` for the transcript.
- **App number** — Open the app’s settings and select **Channels**. Choose a call under the number. Anyone with app access can read the calls, even after the number is removed.

## Answer a request from a call

The number’s bot owns the run. If the app names you as the approver, open the [notification](/use/notifications). Otherwise, find the request for a shared work item in Activity.

1. Open **Activity → Filters**. Choose the app and **Input requested** under **Activity type**.
2. Find the work item and select its request. The request can arrive after the call ends. For an external decision, select **View request**.
3. For an in-app decision, select **Open run** or **Open work**. If neither appears, copy **Run** from **Technical details**. Open `/runs/<run-id>` on your dashboard.
4. Check that the run still needs an answer. [Review the request](/use/approvals).

For shared work items, anyone with app access can answer unless the app names an approver. A run without a work item has no Activity entry. Give its run ID to a Druks admin to open at `/runs/<run-id>`.

## What the voice model knows

Each call starts with a greeting that identifies the automated assistant and tells the caller Druks transcribes the call. The caller can speak after the greeting.

- An agent uses its instructions, its **Phone** instructions and [guest apps](/use/agent-channels#guest-access). It gets no lessons.
- An app uses the Bot’s prompt and caller tools.

The model gets the local time, both numbers, the last 20 lines from this caller’s earlier calls to this number and any subsequent run reports. Hidden numbers start without history.

Druks saves the conversation as it happens. A run’s report becomes available on the caller’s next call. Either party can end a call. It also ends after 15 seconds of silence or five minutes in total.
