---
title: "Teams bot"
---

## Set up the Microsoft Teams bot

The bot shares the Microsoft Teams app registration. Installing it leaves each user’s delegated permissions unchanged.

1. Connect the Microsoft Teams card. See
   [Connect a Microsoft Entra app registration](/services/microsoft).
2. In the Azure portal, create an **Azure Bot**. For **Type of App**, choose
   **Single Tenant**. For **Creation type**, choose **Use existing app
   registration**, and enter the client ID and the tenant ID of the card.
   Druks does not support a multi-tenant bot.
3. Under **Settings → Configuration**, set the **Messaging endpoint** to
   `https://<webhook-host>/_external/msteams/messages/`.
4. Under **Channels**, open **Microsoft Teams**, and click **Apply**.
5. On the connected card in **Settings → Connections**, click
   **Download Teams app**. Only an admin sees the button. The zip holds the
   manifest of the bot and its two icons.
6. Upload the zip in the Teams admin center, under **Teams apps → Manage
   apps**. Or upload it in Teams, under **Apps → Manage your apps → Upload an
   app**.

To read team messages, the bot needs `ChannelMessage.Read.Group`. The team owner grants it on installation if tenant policy permits.
Add the bot separately to each private or shared channel it needs.

File downloads in personal chats depend on Microsoft’s [bot authentication requirements](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/bots-filesv4). The Druks bot uses a client secret.

A person who never installed the app cannot get a message from the bot. To
install it for each person, a Teams admin adds it to a setup policy, under
**Teams apps → Setup policies**.

[Talk to the bot in Teams](/use/teams) · [Troubleshoot replies](/fix/teams-bot)
