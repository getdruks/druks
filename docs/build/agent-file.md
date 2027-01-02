---
title: "Define an agent in Markdown"
sidebarTitle: "Agent file"
---

Save this as `release-notes.md`. Put the settings between the `---` lines and the instructions below them.

```markdown
---
apiVersion: druks/v1
kind: Agent
name: release-notes
label: Release notes
description: Turns a list of changes into release notes.
---

Group the changes I give you under Added, Changed and Fixed.
Skip empty sections. Ask me about any change whose effect is unclear.
```

These five settings are required. [Workflows](/build/yaml/agent) use the slug in `name`. Use lowercase letters and digits with single hyphens between words. To rename the agent, change `label`.

| Optional setting | Example | What it adds |
| --- | --- | --- |
| `skills` | `[copy-editing]` | Enabled skills |
| `services` | `[github]` | Enabled services with a host and sign-in, or enabled MCP servers |
| [`channels`](#channels) | `{phone: {}}` | Where people can reach the agent |
| `parent` | `release-lead` | Another agent to group this one under |

**Check the slug before installation.** If a public agent has that `name`, the file replaces its instructions, label, description, skills, services and parent. It keeps the owner, model, harness, effort, channel addresses, chats and schedules.

[Check the file](/build/check), then [install it](/operate/install-files). A new agent uses the default harness, model and effort. **Everyone** can use it. Only admins can edit it until they assign an owner.

## Channels

Add this inside the YAML settings. Replace `bookings` with an installed [guest app](/build/yaml/guests).

```yaml
channels:
  phone:
    instructions: Ask one question at a time.
    apps: [bookings]
  whatsapp: {}
  slack:
    instructions: Answer in the thread.
```

All three channels accept `instructions`. Only `phone` and `whatsapp` accept `apps`. Druks adds or updates the channels you name and leaves the others alone.

An admin [assigns addresses](/use/agent-channels) and removes channels in the editor. **Inbox → Updates** lists files with missing addresses. Saving writes all channels to the file but omits their addresses.

## If the agent did not load

Druks skips invalid files and keeps the last valid settings. Check **Inbox → Updates** for duplicate labels or slugs, a private agent with that slug, an unavailable skill, service or guest app, or a default model that cannot run Chat. A missing parent leaves the agent ungrouped.

After you correct the cause outside the file, such as a missing skill, Druks loads the file at the next change of any file or at its next start.

## Edit or remove the file

- On the [agent page](/use/agents), **Save changes** and **Move to instructions** write the file immediately. Druks removes comments in the YAML settings. **Try it** leaves the file alone.
- [Installing a change](/operate/install-files) updates the agent at once. Removing the file or changing `name` leaves the original agent in **Studio → Agents**.
- To remove both the agent and the file, select [**Delete agent**](/use/agents#delete-an-agent). An agent created in the editor has no file.
