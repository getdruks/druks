---
title: "A browser profile does not work"
---

If a public page opens signed out, the agent can still read it. For a private page, ask the agent to request a sign-in. In **Studio → Browsers**, check your own profile first. It takes priority over a shared login.

| Message | What to do |
| --- | --- |
| “No browser profile for the site is ready” | Create one in **Browsers** or ask an admin for a shared profile. |
| “Nobody has signed in” | The owner selects **Log in**. For a shared profile, an admin signs in. |
| “The browser profile … is stale” | Ask the profile owner to select **Log in** under **Needs attention**. An admin does this for a shared profile. |

For a shared profile, Druks alerts admins at most once per day per profile. An admin can use the notification link. You can also create your own profile.

## The agent cannot continue in Chat

If the site has no profile, [Chat can open public pages](/use/browser) without a card. For a page that requires an account, ask the agent to request sign-in.

From Slack or another channel, follow the link to web Chat. Find the request under the agent’s reply.

- **Allow** grants this chat access for 30 days. Check the agent, site and profile before you approve.
- **Sign in** opens the site. Sign in and select **Save** before sending another message. Signing in separately from Settings does not resume the agent.
- **No buttons** or **A later message answered this card** means the request is closed. Check for an existing approval or ask the agent again.
- **No turn runs in this conversation** means the browser tool needs an active chat turn. Scheduled chat tasks cannot use this tool.

## A workflow stopped at a login

Open the [workflow question](/use/workflow-browser) and use its sign-in link. A permission for Chat does not cover a workflow. If you see “A schedule gets no browser”, schedule a [workflow with a browser step](/build/yaml/browser) instead of a Chat task.

## The sign-in window closed

| Message | What to do |
| --- | --- |
| “This sign-in window waited too long, and Druks closed it.” | After 30 minutes the window closes. Select **Reload** and sign in again. |
| “No sign-in window is open for this profile.” | Select **Reload** to reopen a saved, canceled or expired window. |
| “You opened Druks at an address that it does not expect.” | Use the dashboard address from [`urls.endpoint`](/operate/network). If unset, ask the administrator to check whether the proxy rewrites `Host`. |
| “Your account cannot open this browser profile.” | Ask the owner to open a personal profile or an admin to open a shared one. |

On the server, search the [web log](/operate/logs) for “Closed the sign-in window socket” after a timeout or “Refused the sign-in window socket” for other errors.
