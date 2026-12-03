from druks.apps import App
from druks.workflows import Instruction

from .bots.base import Bot
from .contracts import AgentDraftOutput, AnswerOutput, ImprovedInstructionsOutput
from .enums import BotAccess


class Chat(App):
    """Live agent sessions per account, and the channels people reach them through.
    The package walk discovers each channel, with its services, webhooks, and routes."""

    name = "chat"
    icon = "messages-square"
    description = "Live agent conversations."
    builtin = True
    bot = Bot(prompt="chat/bot.md", access=BotAccess.PRIVATE)
    run_instruction = Instruction(
        description="does a task that a person gave in a chat, in a fresh box",
        prompt="chat/run_instruction.md",
        contract=AnswerOutput,
    )
    # The agent editor waits while each of these runs, so each gets three minutes. Neither
    # needs an MCP server or a plugin.
    draft_agent = Instruction(
        description="drafts an agent from the job that a person describes",
        prompt="chat/draft_agent.md",
        contract=AgentDraftOutput,
        timeout=180,
        include_plugins=False,
        include_mcp=False,
    )
    improve_instructions = Instruction(
        description="rewrites an agent's instructions to be clear and specific",
        prompt="chat/improve_instructions.md",
        contract=ImprovedInstructionsOutput,
        timeout=180,
        include_plugins=False,
        include_mcp=False,
    )
