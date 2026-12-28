---
title: "Link a WhatsApp number"
sidebarTitle: "WhatsApp number setup"
---

[Connect WAHA](/services/waha) first. A Druks admin links the number. Choose who can use it before you scan the QR code.

| Number | Where to select **Add number** | Who can write |
| --- | --- | --- |
| Public | **Channels** in the settings of an app with a [Bot](/build/python/bot) | Admin and test phones until you [open the number](#open-a-number) |
| Private | **Chat Settings → Channels** | Only people who pair a phone |

**WAHA receives chats on the linked phone.** Use a separate number if you want to keep personal chats private. Replies to the linked phone itself appear in its silent chat with itself.

## Link the phone

1. Select **Add number** in the appropriate settings.
2. In WhatsApp on the phone, open **Linked devices** and scan the QR code.
3. Check that WhatsApp lists Druks as a linked device. The number goes live when WAHA confirms the session.

A public number has separate bot and admin accounts. Neither signs in.
Druks refuses to link a number that another active connection uses.

## Pair an operator’s phone with a private number

Each operator opens **Settings → Phones**, selects **Pair my phone** and sends the one-time code to the linked number from WhatsApp. The linked phone can send the code to itself.
Each paired operator uses their own Druks account and tools. **Unpair my phone** removes your phones from this number. Private numbers have no manual takeover.

## Reconnect or remove a number

If WhatsApp unlinks the device, the number shows **Disconnected**.
Use **Link again** and scan the new code to keep the chats, admin and paired phones.

**Remove** deletes the WAHA session and key and ends pauses in the number’s chats.
Druks keeps the connection and chats as history. Linking again after removal creates a new connection.

## Open a number

Only a Druks admin can change access. Add test phones with country codes, such as `+41791234567`, beside **Add admin**.
While the number is closed, Druks logs and ignores messages from other phones without saving the content or starting a turn.

Select **Open number** to answer anyone. Select **Close number** to restrict access again.

[Send a message](/use/whatsapp).
