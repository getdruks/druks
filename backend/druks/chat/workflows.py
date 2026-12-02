from datetime import UTC, datetime

from dbos import DBOS, StepOptions
from sqlalchemy import select

from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.db import db_session
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied
from druks.harnesses.connections import connect_subscription
from druks.harnesses.exceptions import ConnectError
from druks.harnesses.providers import OpenAiProvider
from druks.workflows import FatalError, Workflow

from .app import Chat
from .models import Conversation
from .service import deliver, publish, write_model_message


class RunInstruction(Workflow):
    """Does a task that a person gave in a chat, in a fresh box, as the chat's agent. The
    run reports the task and its answer to the chat."""

    async def run(self, instruction: str) -> dict[str, str]:
        conversation = await Conversation.get_or_none(db_session(), self.conversation_id)
        if not conversation:
            deleted_with_agent = await db_session().scalar(
                select(Agent.deleted_at)
                .join(Conversation, Conversation.agent_id == Agent.id)
                .where(Conversation.id == self.conversation_id)
            )
            if deleted_with_agent:
                raise FatalError("The conversation was deleted with its agent.")
            raise FatalError("The conversation was deleted.")
        # The agent can change owner or turn private after the conversation began.
        if conversation.agent and not conversation.account.can_talk_to(conversation.agent):
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
        answer = await Chat.run_instruction(
            conversation_id=conversation.id, instruction=instruction
        )
        # A schedule starts the run outside any turn, so the chat holds no call that names
        # this run. The task in the result tells the agent which ask the answer is for.
        return {"task": instruction, "answer": answer}


@DBOS.workflow(name="chat.wait_for_sign_in")
async def wait_for_sign_in(
    account_id: str, flow_id: str, onboarding_id: str, interval: int
) -> None:
    """Poll the person's ChatGPT sign-in until they approve it, cancel it, or it ends.
    Then their open Set up Druks reads the model card again."""
    options = StepOptions(name="chat.wait_for_sign_in.poll")
    poll = await DBOS.run_step_async(options, poll_sign_in, account_id, flow_id)
    while poll["is_waiting"]:
        await DBOS.sleep_async(interval)
        poll = await DBOS.run_step_async(options, poll_sign_in, account_id, flow_id)
    await publish(onboarding_id, {"type": "messages"})
    if poll["conversation_id"]:
        await DBOS.start_workflow_async(deliver, poll["conversation_id"])


async def poll_sign_in(account_id: str, flow_id: str) -> dict:
    """One poll of the person's ChatGPT sign-in. An approval stores their subscription.
    DBOS keeps a step's result in Postgres, so the result holds no credential."""
    sign_in = await OpenAiProvider.get_sign_in(account_id)
    # A Cancel or a new start ends the flow, and so does its deadline.
    if (
        not sign_in
        or sign_in["flow_id"] != flow_id
        or datetime.fromisoformat(sign_in["deadline"]) <= datetime.now(UTC)
    ):
        return {"is_waiting": False, "conversation_id": None}
    try:
        completed = await OpenAiProvider.check_connection(flow_id=flow_id)
    except ConnectError as error:
        await OpenAiProvider.fail_sign_in(account_id, flow_id, str(error))
        return {"is_waiting": False, "conversation_id": None}
    if not completed:
        return {"is_waiting": True, "conversation_id": None}
    async with step_session() as session:
        await connect_subscription(
            session, OpenAiProvider(), await session.get(Account, account_id), completed
        )
        conversation_id = await write_model_message(session, account_id)
    await OpenAiProvider.end_sign_in(account_id)
    return {"is_waiting": False, "conversation_id": conversation_id}
