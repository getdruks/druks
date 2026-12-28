---
title: "Use a browser in Chat"
sidebarTitle: "Browser in Chat"
---

Ask the agent to open a public URL. It can read pages and submit public forms without a login. You need a signed-in web chat or a channel linked to your account.

## Allow one chat

When the agent needs a login, check the site, profile and agent on the card.

| Button | What it does |
| --- | --- |
| **Allow** | Lets this chat use the saved login for 30 days. |
| **Sign in** | Opens the site. Sign in and select **Save** to let the agent continue with your own profile. |
| **Not now** | Declines access. Sending another message also closes the request. |

Each chat needs its own permission. To withdraw it, open **Studio → Browsers**, select the profile and use **Remove** under **Allowed in**.

## Create a profile

**Check the account before saving.** The sign-in window can reuse an earlier login. A [Python app](/build/python/browser) can borrow your ready login for the site without asking.

Only admins can create shared profiles. [Unattended workflows](/use/workflow-browser#whose-login-does-the-agent-use) can use them without approval. Give the shared account only the permissions they need.

Open **Studio → Browsers → New profile**. Enter the site, sign in and save. Druks keeps personal and shared logins separate.

Druks checks your profiles before shared ones. Within each group, the most specific site wins. A profile for `example.com` covers its subdomains. If your profile needs a login, the page opens signed out even if a shared login is ready.

**Read only** starts on. It allows only GET requests to the site and parent domains used by its cookies. Some sites need POST to display data. [Check the restriction](/fix/browser-network#a-form-does-nothing) before you allow changes.

## Switch between sites

Chat keeps personal and shared logins in separate browsers. If a link opens signed out, ask the agent to open the destination URL directly. A new sign-in updates the open browser. Browsers close after 15 idle minutes. Chat does not save later cookie changes to your profile.

[Allow a workflow](/use/workflow-browser) · [Watch the browser](/use/recordings) · [Fix a login](/fix/browser)
