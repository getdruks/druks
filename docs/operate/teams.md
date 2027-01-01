---
title: "Accounts and team access"
---

On [Druks Cloud](/start/cloud), an owner opens **Clouds → Manage → Members**, enters an email address, selects **Member** or **Owner**, then **Invite**. The person signs in with that address. Cloud ownership does not grant Druks admin rights.

## Manage accounts

On Cloud and [servers with header or JWT sign-in](/operate/identity), the first person to sign in becomes the admin and default account. Others start as members.

| Change | Where |
| --- | --- |
| Give someone admin rights | **Settings → People**. Keep at least one admin. |
| Restrict an app | **Settings → Teams**. Add the app to a team and select its members. |
| Schedule a restricted app | Grant access to the default account for unattended timers, the [sign-in owner](/fix/triggers#a-scheduled-workflow-skipped-a-row) for their rows or the person scheduling work in Chat. |

## Who can open an app?

Admins can open every app. Everyone can open built-in apps and apps outside teams. For a restricted app, membership in any team that lists it is enough.

Each app controls access to starts, questions, runs, transcripts, files and artifacts, even on a shared subject. Disabling an app hides all its runs.

Admins manage shared settings and credentials. Members manage their preferences, subscriptions, API tokens, [browser profiles](/use/browser) and connections. Unattended calls use the default account’s subscriptions. Installation API keys are shared.

## End access

**Blocking sign-in leaves API tokens, schedules and chat sign-ins active.**

On Druks Cloud, only the person can [revoke their tokens](/connect/tokens#revoke-a-token). Have them revoke each token and check its status before you block sign-in.

On your own server, block the person's sign-in first. Then run this command from the Compose directory:

```bash
docker compose exec -T web druks accounts offboard alice@example.com
```

It revokes the person's tokens, deletes their schedules and reminders, disconnects the services they connected, unpairs their phones from private WhatsApp numbers, deletes their own [browser profiles](/use/browser) with the saved logins and removes their admin role. **You cannot undo it.** Work that uses one of their connections or browser logins stops working. Their chats, agents and runs stay, and work in progress continues, but fails where it needs an ended connection, login or token. If the person returns, they connect their services, create tokens and sign in to each site again. It is safe to repeat.

| `status` | Result |
| --- | --- |
| `offboarded` | Everything above ended. The only admin keeps the admin role. |
| `default_account` | Tokens, schedules and reminders ended. The account keeps its connections, browser profiles and admin role, because unattended work uses them, so Druks still answers the person in connected chat services and on paired phones. |

If the person's phone is the admin of a public WhatsApp number, it stays the admin. Select **Add admin** for that number and [send the code from another phone](/use/whatsapp).

## Who can answer?

In Slack and Microsoft Teams the chat participant answers. Account notifications use the linked account. An anonymous answer link works only for an unrestricted app. A refusal leaves the question open.

Software Factory uses repository write permission for pull request reviews. See [build attribution](/use/assignment).
