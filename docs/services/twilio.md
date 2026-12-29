---
title: "Twilio"
description: "Link a phone number to an agent or to an app's public Bot."
---

Druks uses the Twilio account to list phone numbers and send incoming calls
to Druks. Connect **Twilio** and **Voice** and set the public address for
calls. See [Calls in configuration](/configuration#calls).

## Link a number

An admin can give an agent one phone number.

1. Open the agent editor. On **Agent**, choose **Everyone**.
2. Select **Channels** and **Add channel**. Choose **Phone**.
3. Choose a **Number**. You can add instructions for calls.
4. Select **Add channel**. Save the agent.

For a public Bot, open **Channels** in the app's settings. When **Voice**
is connected, choose a number and select **Add number**.

Druks lists free numbers that can take calls. It skips numbers that a TwiML
App or a SIP trunk handles. See Twilio's
[IncomingPhoneNumber reference](https://www.twilio.com/docs/phone-numbers/api/incomingphonenumber-resource).

## Free a number

On the agent's **Channels** tab, edit **Phone**, select **Remove channel**,
and save. For an app, select **Remove** beside the number. Druks clears the
voice URL in Twilio and stops answering calls. If you link the number again,
it gets a new connection. If you disconnect Twilio, Druks unlinks all its
numbers and removes the **Phone** channels from agents.

See [Calls in Chat](/chat#calls) for what the voice model reads and who can
read the calls.
