---
title: "A reply did not arrive"
---

Open the conversation in web Chat first. Check for **Queued**, an error or a saved reply before you resend anything. An earlier turn may still be running.

## A message says Failed or Interrupted

- **Failed** — Read the reason below the message. Fix the setting or [reconnect the provider](/operate/providers) before selecting **Send again**. Druks never resends a failed message automatically.
- **Interrupted** — Chat keeps the text and tool calls that arrived before the interruption. Slack, GitHub and WhatsApp do not receive that partial reply. Check for completed actions before asking again.

## A channel did not deliver the reply

Druks saves the reply and queues delivery together. If Slack, Teams, WhatsApp or GitHub refuses delivery, Druks tries up to five times without repeating the agent turn. After the last attempt, read the reply in web Chat.

Long replies go out in parts. Druks skips confirmed parts on retry. An unconfirmed part can arrive twice. If a person takes over before delivery, Druks holds back the agent’s reply.

## The server or sandbox restarted

- If Druks restarted while the agent was running, it tries to follow the same turn from the last read position.
- After 270 minutes without activity, the sandbox lease expires. Your next message opens a fresh sandbox with the saved session from the last completed turn.
- If a session fails to load and no session files remain in the sandbox, the next attempt restores the archive or starts a new session. If files remain, Druks keeps the session and reports the failed attempt.

[Check agent startup](/fix/agent) · [Check Microsoft Teams](/fix/teams-bot)
