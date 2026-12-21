import logging
from datetime import UTC, datetime

from dbos import DBOS, StepOptions
from sqlalchemy import select

from druks.accounts.models import Account
from druks.agents.constants import LESSONS_CAP, PRIVATE_AGENT_MESSAGE
from druks.agents.enums import LessonState
from druks.agents.models import Agent, Lesson
from druks.db import atomic, db_session
from druks.durable.engine import step_session
from druks.exceptions import PermissionDenied, ValidationError
from druks.harnesses.connections import connect_subscription
from druks.harnesses.exceptions import ConnectError, HarnessError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import OpenAiProvider
from druks.harnesses.registry import get_harnesses
from druks.locks import lock
from druks.services.sign_ins import list_sign_ins
from druks.skills.models import Skill
from druks.workflows import FatalError, Workflow, step

from . import service
from .app import Chat
from .constants import LESSON_SEND_QUESTION, REVIEW_WORKFLOW
from .enums import MessageRole
from .models import Conversation, Message

logger = logging.getLogger(__name__)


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


class ProposeLesson(Workflow):
    """Reviews the messages of a conversation with a saved agent from the last review up to
    ``until_message_id``, and proposes at most one change to the agent's lessons. Most
    reviews propose nothing. The proposal belongs to the conversation's account, the
    person who wrote the correction. Only the conversation of an operator is reviewed: on
    a public number, every outside person writes under the number's bot account. A "Try
    it" conversation is never reviewed. The conversation then asks its person about the
    proposal. A proposal from a conversation that read outside content is flagged with
    what it read, and its owner decides it on the agent's page only. Returns the id of the
    proposal, or None.

    The starter passes the newest message that it waited on. Then a run that Druks
    recovers reads the same messages as the agent call that it resumes."""

    async def run_multistep(self, conversation_id: str, until_message_id: str) -> str | None:
        # The reviews of a conversation take turns, so each one reads the mark that the one
        # before it stored.
        async with lock(f"chat:{conversation_id}:review"):
            asked = await self.propose(conversation_id, until_message_id)
            # Another review that ended at the same message finds the same proposal, and
            # neither asks about it nor returns it.
            if asked and await self.claim(asked["lesson"]):
                # The reply goes out in a step of its own, after the step that stores it
                # commits. A replay that finds the stored reply then sends it.
                if asked["reply"]:
                    await self.send_question(conversation_id, asked["reply"], asked["is_shown"])
                return asked["lesson"]

    @step
    async def propose(self, conversation_id: str, until_message_id: str) -> dict | None:
        """Review the messages, store the proposal, and store the reply that asks about it.
        Returns the proposal, the reply, and whether a card posts the reply."""
        session = db_session()
        conversation = await session.get(Conversation, conversation_id)
        if not conversation.has_lesson_reviews:
            return
        until = await session.get(Message, until_message_id)
        if conversation.reviewed_message_id == until.id:
            # A rerun after the step committed and before DBOS kept its result finds the
            # proposal of this review and the reply that it stored and has not sent.
            lesson = await session.scalar(
                select(Lesson).where(
                    Lesson.conversation_id == conversation.id,
                    Lesson.reviewed_message_id == until.id,
                )
            )
            if lesson:
                reply = await session.scalar(
                    select(Message)
                    .where(
                        Message.conversation_id == conversation.id,
                        Message.lesson_id == lesson.id,
                    )
                    .order_by(Message.created_at, Message.id)
                    .limit(1)
                )
                # Only the owner's own flagged proposal asks nothing.
                is_asked = (
                    not lesson.is_flagged or lesson.corrected_by != conversation.agent.owner_id
                )
                channel = conversation.channel
                # Each question about a lesson has choices and no fields, so one stands for all.
                is_shown = bool(
                    is_asked and channel and channel.shows_question(LESSON_SEND_QUESTION)
                )
                return {"lesson": lesson.id, "reply": reply and reply.id, "is_shown": is_shown}
            return
        reviewed_messages, new_messages = await conversation.list_messages_for_review(
            session, until
        )
        if not any(message.role == MessageRole.USER for message in new_messages):
            return
        agent = conversation.agent
        lessons = await agent.list_lessons(session)
        messages = [
            {
                "role": "person" if message.role == MessageRole.USER else "agent",
                "text": message.review_text,
            }
            for message in [*reviewed_messages, *new_messages]
        ]
        proposal = await Chat.propose_lesson(
            agent=agent.prompt,
            lessons=[{"id": lesson.id, "text": lesson.text} for lesson in lessons],
            waiting_rules=[
                lesson.text
                for lesson in await agent.list_lessons(
                    session, states=(LessonState.UNSENT, LessonState.PROPOSED)
                )
                if lesson.state == LessonState.PROPOSED
                or lesson.corrected_by == conversation.account_id
            ],
            declined_rules=[
                lesson.text
                for lesson in await agent.list_lessons(
                    session, states=(LessonState.WITHDRAWN, LessonState.DECLINED)
                )
                if lesson.state == LessonState.DECLINED
                or lesson.corrected_by == conversation.account_id
            ],
            size=sum(len(lesson.text) for lesson in lessons),
            cap=LESSONS_CAP,
            reviewed_messages=messages[: len(reviewed_messages)],
            new_messages=messages[len(reviewed_messages) :],
        )
        logger.info(
            "The review of conversation %s read %d new messages for agent %s.",
            conversation.id,
            len(new_messages),
            agent.id,
        )
        text = proposal.text.strip()
        outside_read = await conversation.get_outside_read(session, until) if text else None
        lesson = reply = None
        is_shown = False
        async with atomic():
            conversation.reviewed_message_id = until.id
            if text:
                try:
                    lesson = await Lesson.propose(
                        session,
                        agent_id=agent.id,
                        text=text,
                        corrected_by=conversation.account_id,
                        conversation_id=conversation.id,
                        reviewed_message_id=until.id,
                        replaces=proposal.replaces,
                        outside_read=outside_read,
                    )
                except ValidationError as error:
                    # The review read the messages. A later review reads only newer ones.
                    logger.info(
                        "Druks drops the lesson that the review of conversation %s proposed: %s",
                        conversation.id,
                        error,
                    )
                    return
                replaced_size = sum(
                    len(replaced.text) for replaced in lessons if replaced.id in lesson.replaces
                )
                logger.info(
                    "Lesson %s of agent %s is proposed. It replaces %d lessons of %d "
                    "characters with %d.",
                    lesson.id,
                    agent.id,
                    len(lesson.replaces),
                    replaced_size,
                    len(lesson.text),
                )
                if lesson.state != LessonState.BLOCKED:
                    reply, is_shown = await service.ask_about_lesson(session, conversation, lesson)
        if lesson:
            return {"lesson": lesson.id, "reply": reply and reply.id, "is_shown": is_shown}

    @step
    async def claim(self, lesson_id: str) -> bool:
        return await service.claim_lesson_review(db_session(), lesson_id, self.workflow_id)

    @step
    async def send_question(self, conversation_id: str, reply_id: str, is_shown: bool) -> None:
        session = db_session()
        conversation = await session.get(Conversation, conversation_id)
        reply = await session.get(Message, reply_id)
        await service.send_lesson_question(session, conversation, reply, is_shown=is_shown)


@DBOS.workflow(name=REVIEW_WORKFLOW)
async def start_review(conversation_id: str, until_message_id: str) -> None:
    """Start the review of the conversation up to ``until_message_id``. DBOS runs this
    workflow when the conversation stayed quiet: ``service.queue_review`` delays it. The
    start names no account, so the review runs as the default account. A conversation that
    was deleted during the wait gets no review."""
    options = StepOptions(name="chat.review.read")
    if await DBOS.run_step_async(options, has_lesson_reviews, conversation_id):
        await ProposeLesson.start(
            subject=None, conversation_id=conversation_id, until_message_id=until_message_id
        )


async def has_lesson_reviews(conversation_id: str) -> bool:
    async with step_session() as session:
        return (await session.get(Conversation, conversation_id)).has_lesson_reviews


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
