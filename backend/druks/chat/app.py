from druks.apps import App
from druks.workflows import Instruction

from . import contracts
from .bots.base import Bot
from .enums import BotAccess


class Chat(App):
    """Live agent sessions per account, and the channels people reach them through.
    The package walk discovers each channel, with its services, webhooks, and routes."""

    name = "chat"
    icon = "messages-square"
    description = "Live agent conversations."
    builtin = True
    bot = Bot(prompt="chat/bot.md", access=BotAccess.PRIVATE)
    run_task = Instruction(
        description="does a task that a person gave in a chat, in a fresh box",
        prompt="chat/run_task.md",
        contract=contracts.AnswerOutput,
    )
    # The agent editor waits while each of these runs, so each gets three minutes. Neither
    # needs an MCP server or a plugin.
    draft_agent = Instruction(
        description="drafts an agent from the job that a person describes",
        prompt="chat/draft_agent.md",
        contract=contracts.AgentDraftOutput,
        timeout=180,
        include_plugins=False,
        include_mcp=False,
    )
    improve_instructions = Instruction(
        description="rewrites an agent's instructions to be clear and specific",
        prompt="chat/improve_instructions.md",
        contract=contracts.ImprovedInstructionsOutput,
        timeout=180,
        include_plugins=False,
        include_mcp=False,
    )
    # A review reads a conversation, which can quote a mail, a ticket or a web page. Its
    # call gets no MCP server and no service secret.
    propose_lesson = Instruction(
        description=(
            "proposes at most one lesson from the new messages of a conversation with a saved agent"
        ),
        prompt="chat/propose_lesson.md",
        contract=contracts.LessonProposalOutput,
        include_plugins=False,
        include_mcp=False,
    )
