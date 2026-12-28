---
title: "Give your team its first agent"
sidebarTitle: "Your first agent"
hideFooterPagination: true
---

Teach an agent to turn meeting notes into action items. You need a model but no service connections.

## Connect a model

Open your dashboard, [sign in to Druks Cloud](/start/cloud) or [install Druks locally](/start/local).

If you need a model, open **Chat → Set up Druks**. Connect your [Claude or ChatGPT plan](/operate/providers) or select **Use this** for an available plan or team key.

If you see **Continue**, a model is already connected. That button starts the setup chat. You can go straight to Studio.

## Describe the job

Open **Studio → Agents → New agent**. In **Describe the job**, enter this request.

```text wrap
Turn meeting notes into a list of actions. For each action, give the owner and due date. Mark missing details as “Unassigned” or “No date”. Use only the notes I paste.
```

Drafting uses your plan or the team key, depending on [admin settings](/operate/models). Select **Fill in the form**. [No model available?](/fix/agent#no-model-can-run-this-agent)

1. Name the agent **Meeting actions**.
2. Choose **Only you** to use your plan. **Everyone** shares the agent and its instructions with your whole organization. It needs a team key or the default account’s subscription. Check [who pays](/use/agent-access) under **Model**.
3. Review the instructions. Open **Skills and services** and clear any selected services. [Previews](/use/preview) can run real tools and have no cost cap.

## Test the draft

In **Try it**, send these notes.

```text wrap
Maya will send the proposal by 2027-03-15. We also need to book a room. No one volunteered.
```

Expect **Maya** and **2027-03-15** for the proposal, **Unassigned** and **No date** for the room.

## Use the saved agent

Select **Create agent**, then **Chat now**. Send new notes without repeating the instructions.

```text wrap
Leo will update the budget. Nina will call the supplier by 2027-03-16.
```

Look for **No date** for Leo and **2027-03-16** for Nina.

**Test sharing on Cloud or a [server with individual sign-ins](/operate/teams).** If you chose **Everyone**, ask a teammate to open **Studio → Agents**. They select **From coworkers**, then **Meeting actions** and **New** beside **Your chat**. You each get a separate chat.
