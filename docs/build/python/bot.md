---
title: "Expose an app through a bot"
---

A `Bot` gives people access to selected app tools through a linked channel. For example, an app can answer a [WhatsApp number](/use/whatsapp) or [phone calls](/use/calls).

**Check who can contact the number.** A closed public WhatsApp number accepts the admin and test phones. An open one accepts anyone. Each direct sender gets a separate conversation.

Declare one `bot` attribute on the app class.

```python
from druks.chat import Bot
from druks.apps import App

class Helpdesk(App):
    name = "helpdesk"

    bot = Bot(
        prompt="helpdesk/bot.md",
        user_tools=("get_ticket", "request_access"),
        admin_tools=("list_requests",),
    )
```

- `prompt` names a template, like an instruction's prompt. Druks renders it with
  `source` and `thread_id`. Druks gives the result to the agent as its system
  prompt.
- `user_tools` are the tools of each person who writes to the connection.
  A person who signs in at [MCP](/operate/mcp-access) can call them too.
  Druks does not use the Bot's `prompt` there.
- `admin_tools` are the tools of the number's admin. The admin also gets
  Druks's admin prompt, `get_gate`, `answer_gate`, `chat_resume_conversation`,
  and the [reminder](/use/reminders) tools.

`source` identifies the channel, such as `web` or `whatsapp`. `thread_id` names the
WhatsApp group of a group conversation. It is empty in a direct chat.

For a WhatsApp group, Druks gives the agent `chat_read_thread` and `chat_read_file` to read the conversation and attachments.

## Declare tools

Each name in `user_tools` and `admin_tools` must match the `operation_id` of an app route tagged `bot`. Druks refuses to start if a route is missing. In the example, define `get_ticket` and `list_requests` alongside the `request_access` route below.

Give each route a docstring and an explicit `operation_id`. Druks prefixes the tool name with the app name. Add the `agent` tag only if an operator’s agent should also have access. The bot itself has no shell, file or web tools.

Declare `user: BotUser` to read the sender’s identity.

```python
from typing import Annotated

from fastapi import APIRouter, Body

from druks.chat import BotUser

from .workflows import GrantAccess

router = APIRouter(prefix="/access")

@router.post("", tags=["bot"], operation_id="request_access")
async def request_access(system: Annotated[str, Body(embed=True)], user: BotUser) -> str:
    """Ask an admin to approve access to a system for the person writing."""
    return await GrantAccess.dispatch(system=system, user_id=user.id)
```

| Field | Value |
| --- | --- |
| `id` | The person's id on the channel, such as a WhatsApp id or a caller's number. It is always set. |
| `name` | The person's name, or empty when the channel does not have it. |
| `phone` | The person's phone number, or empty when the channel does not have it. |
| `source` | The channel of the conversation, such as `whatsapp` or `call`. |

Druks fills `user` from the conversation that the tool call came from. `user`
then never appears in the tool's input schema. A route that takes `BotUser`
refuses a call from outside a conversation.

## Start work from a conversation

A run that a bot tool starts remembers its conversation. Ask for approval with
an in-app question, `self.review()`. Druks then asks the number's admin in the
admin's own chat. A [named approver](/build/python/gates#choose-the-approver) takes precedence.

The bot reports the result or failure in the original conversation. If the workflow returns no value, the bot reports completion. Cancelled runs produce no message.

To withdraw a request that waits, cancel it in a bot tool:
`await GrantAccess.cancel(request)`. A subject has one active run for each
workflow. Cancel a request before you start a changed one.

The Bot has a row in the app's **Settings → Bots** under the id `<app>.bot`.
Its harness, model, billing, effort, and timeout resolve like an instruction's.
The timeout is the longest that one turn can run. `timeout=` on the Bot declares
its default. The harness must have a chat adapter, as for Chat: Claude Code,
Codex, or OpenCode.
