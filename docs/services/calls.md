---
title: "Twilio and Voice"
---

## Connect Twilio and Voice

First [deploy the calls server](/operate/calls).

Druks answers phone calls on your Twilio numbers. Calls need two cards in
**Settings → Connections**:

- **Twilio.** Enter your account SID and auth token. Druks checks them with
  Twilio when you save the card.
- **Voice.** Enter the voice model, its API key, and a voice name if you want
  one. Write the model with its vendor, for example `openai/gpt-realtime-mini`
  or `google/gemini-2.5-flash-native-audio`. A voice name is the vendor's name
  for a voice, such as `marin` or `Kore`. Leave it empty to use the vendor's
  default.

On the **Voice** card, an OpenAI model can also name the transcription model,
which writes the caller's words as text. Leave it empty to use
`gpt-4o-mini-transcribe`. It can also name the languages that callers speak, as
two-letter codes such as `pl, en`. Without them, the transcription model guesses
a language for each line, and a short line can come out in another language or
alphabet. **Only `gpt-transcribe` takes more than one language. With another
transcription model, OpenAI refuses the call, and it ends at once.** Druks checks
that the model's vendor is `openai` or `google`, the two that the calls server
runs, and that each language is a two-letter code.

## Link a number

Set `urls.webhook_host` or `urls.endpoint` first. **Linking a number replaces its Twilio voice URL** with `https://<webhook-host>/_external/twilio/calls/`.

- **Agent** — [Add a Phone channel](/use/agent-channels) to an **Everyone** agent. You need no app or Bot.
- **App with a public Bot** — Open the app’s settings, select **Channels**, choose a number and select **Add number**.

The picker lists free numbers that can take calls. It excludes numbers handled by a TwiML App or SIP trunk. Call the number and listen for the greeting. [Review the transcript](/use/calls).

## Free a number

[Remove the agent channel](/use/agent-channels#remove-a-channel) or select **Remove** beside the app’s number. Druks clears the Twilio voice URL and stops answering. Linking the number again creates a new connection.

**Disconnecting Twilio unlinks every number and removes the agent channels that use those numbers.**
