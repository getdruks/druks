from contextlib import suppress
from datetime import UTC, datetime

from dbos import DBOS, StepOptions
from sqlalchemy import select, update

from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.db import db_session
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied, ValidationError
from druks.harnesses.connections import connect_subscription
from druks.harnesses.exceptions import ConnectError, HarnessError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import OpenAiProvider
from druks.harnesses.registry import get_harnesses
from druks.services.sign_ins import list_sign_ins
from druks.skills.models import Skill
from druks.workflows import FatalError, Workflow

from . import service
from .app import Chat
from .bots import service as bot_service
from .bots.constants import PAUSE_SECONDS, PAUSE_TOPIC
from .constants import CANCEL_TURNS_WORKFLOW, POST_CANCEL_WORKFLOW
from .enums import MessageState, PauseSignal
from .exceptions import ChatSandboxGone
from .models import Conversation, Message


class RunTask(Workflow):
    """Does a task that a person gave in a chat, in a fresh box, as the chat's agent. The
    run reports the task and its answer to the chat, unless a schedule started it and the
    agent has nothing to report. A task that the agent could not do fails the run with the
    agent's reason."""

    async def run(self, task: str, item: str | None = None) -> dict[str, str | bool | None]:
        conversation = await db_session().get(Conversation, self.conversation_id)
        if not conversation.is_active:
            raise FatalError("The conversation was deleted.")
        # The agent can change owner or turn private after the conversation began.
        if conversation.agent and not conversation.account.can_talk_to(conversation.agent):
            owner = await db_session().get(Account, conversation.agent.owner_id)
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE.format(owner=owner.username))
        output = await Chat.run_task(agent_id=conversation.agent_id, task=task, item=item)
        if output.is_done:
            # A schedule starts the run outside any turn, so the chat holds no call that
            # names this run. The task and the item in the result tell the agent which ask
            # the answer is for.
            return {
                "task": task,
                "item": item,
                "answer": output.answer,
                "summary": output.summary,
                "has_report": output.has_report,
            }
        raise FatalError(output.answer)


class DraftAgent(Workflow):
    """Drafts an agent from the job that a person describes. Druks does not save the
    draft. The draft names only enabled skills, only services that an agent can list, and
    a harness, model and access that can run. It keeps the given harness and model when
    they can run with the drafted access. A choice that cannot run becomes the given one,
    or else the first that can."""

    async def run(self, prompt: str, harness: str, model: str, is_private: bool) -> dict:
        session = db_session()
        choices = []
        for catalog in await ProviderCatalog.list_all(session):
            if not catalog.models:
                continue
            for installed_harness in get_harnesses():
                for private_access in (True, False):
                    candidate = Agent(
                        harness=installed_harness.name,
                        model=catalog.models[0]["id"],
                        is_private=private_access,
                        owner_id=self.account_id,
                    )
                    try:
                        await Agent.check_harness(
                            session, candidate.harness, candidate.model, private_access
                        )
                        await candidate.get_config(session)
                    except (HarnessError, ValidationError):
                        continue
                    choices.extend(
                        {
                            "harness": installed_harness.name,
                            "model": catalog_model["id"],
                            "is_private": private_access,
                        }
                        for catalog_model in catalog.models
                    )
        if not choices:
            raise ValidationError(
                "No model can run this agent. Connect a subscription or add a shared API key "
                "in Settings → Providers."
            )
        skills = await Skill.list_enabled(session)
        services = {
            sign_in["name"]: sign_in["title"]
            for sign_in in await list_sign_ins(session, self.account_id)
        }
        draft = await Chat.draft_agent(
            prompt=prompt,
            choices=choices,
            skills=[{"name": skill.name, "description": skill.description} for skill in skills],
            services=[{"name": name, "title": title} for name, title in services.items()],
        )
        preferences = [
            {"harness": harness, "model": model, "is_private": draft.is_private},
            {"harness": draft.harness, "model": draft.model, "is_private": draft.is_private},
            {"harness": harness, "model": model, "is_private": is_private},
        ]
        choice = next(
            (preference for preference in preferences if preference in choices), choices[0]
        )
        await Agent.check_harness(session, **choice)
        enabled_names = {skill.name for skill in skills}
        return {
            "name": draft.name,
            "description": draft.description,
            "instructions": draft.instructions,
            "skills": await Agent.get_skills(
                session, [name for name in draft.skills if name in enabled_names]
            ),
            "services": [name for name in dict.fromkeys(draft.services) if name in services],
            **choice,
        }


class ImproveInstructions(Workflow):
    """Rewrites an agent's instructions to be clear and specific. Druks does not save
    them."""

    async def run(self, instructions: str) -> str:
        return await Chat.improve_instructions(instructions=instructions)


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
    await service.publish(onboarding_id, {"type": "messages"})
    if poll["conversation_id"]:
        await DBOS.start_workflow_async(service.deliver, poll["conversation_id"])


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
        account = await session.get(Account, account_id)
        if not account.is_default:
            await account.update_preferences(chat_subscription=OpenAiProvider.id)
        await connect_subscription(session, OpenAiProvider(), account, completed)
        conversation_id = await service.write_model_message(session, account_id)
    await OpenAiProvider.end_sign_in(account_id)
    return {"is_waiting": False, "conversation_id": conversation_id}


@DBOS.workflow(name=POST_CANCEL_WORKFLOW)
async def post_cancel(run_id: str) -> None:
    """Post a cancelled run's report to the chat that started it. `Run.cancel` queues it
    by name."""
    conversation_id = await DBOS.run_step_async(
        StepOptions(name="chat.post_cancel.report", retries_allowed=True, max_attempts=5),
        service.report_cancel,
        run_id,
    )
    if conversation_id:
        await DBOS.start_workflow_async(service.deliver, conversation_id)


@DBOS.workflow(name=CANCEL_TURNS_WORKFLOW)
async def cancel_turns(conversation_id: str) -> None:
    async def cancel() -> None:
        await service.publish(conversation_id, {"type": "messages"})
        async with step_session() as session:
            conversation = await session.get(Conversation, conversation_id)
            message = await session.scalar(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.state == MessageState.DELIVERED,
                )
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(1)
            )
            if message:
                with suppress(ChatSandboxGone):
                    await service.cancel_turn(session, conversation, message)
            await session.execute(
                update(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.state.in_(
                        (MessageState.PENDING, MessageState.DEFERRED, MessageState.DELIVERED)
                    ),
                )
                .values(state=MessageState.CANCELLED)
            )

    await DBOS.run_step_async(
        StepOptions(name="chat.cancel_turns.cancel", retries_allowed=True, max_attempts=5),
        cancel,
    )


@DBOS.workflow(name="chat.pause")
async def pause(conversation_id: str) -> None:
    """Hold the chat's turns while a person answers it from the number's phone. The
    pause ends when the phone stays quiet for a time, or when the admin resumes the chat."""
    admin_id = await DBOS.run_step_async(
        StepOptions(name="chat.pause.report"), bot_service.report_pause, conversation_id
    )
    if admin_id:
        await DBOS.start_workflow_async(service.deliver, admin_id)
    while await DBOS.recv_async(PAUSE_TOPIC, timeout_seconds=PAUSE_SECONDS) == PauseSignal.EXTEND:
        continue
