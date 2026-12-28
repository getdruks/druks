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

**Blocking sign-in leaves API tokens active.** Only the owner can [revoke personal tokens](/connect/tokens#revoke-a-token) in Druks. Have them revoke each token and check its status before you block sign-in.

## Who can answer?

In Slack and Microsoft Teams the chat participant answers. Account notifications use the linked account. An anonymous answer link works only for an unrestricted app. A refusal leaves the question open.

Software Factory uses repository write permission for pull request reviews. See [build attribution](/use/assignment).
