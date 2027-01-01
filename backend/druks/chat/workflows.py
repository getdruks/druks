import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from dbos import DBOS, StepOptions

from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.db import atomic, db_session
from druks.durable.engine import step_session
from druks.durable.models import Run
from druks.exceptions import PermissionDenied, ValidationError
from druks.harnesses.connections import connect_subscription
from druks.harnesses.exceptions import ConnectError, HarnessError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import OpenAiProvider
from druks.harnesses.registry import get_harnesses
from druks.lessons.constants import LESSONS_CAP
from druks.lessons.enums import LessonState
from druks.lessons.models import Lesson
from druks.locks import lock
from druks.services.sign_ins import list_sign_ins
from druks.skills.models import Skill
from druks.workflows import FatalError, Workflow, step

from . import service
from .app import Chat
from .constants import LESSON_REVIEW_WORKFLOW
from .enums import MessageRole
from .models import Conversation, Message

logger = logging.getLogger(__name__)


class RunTask(Workflow):
    """Does a task that a person gave in a chat, in a fresh box, as the agent of the chat
    or of the schedule. The run reports the task and its answer to the chat, unless a
    schedule started it and the agent has nothing to report. A task that the agent could
    not do fails the run with the agent's reason."""

    _always_reports = False

    async def run(self, task: str, item: str | None = None) -> dict[str, str | bool | None]:
        session = db_session()
        run = await session.get(Run, self.workflow_id)
        if self.conversation_id:
            caller = await session.get(Conversation, self.conversation_id)
            if not caller.is_active:
                raise FatalError("The conversation was deleted.")
        else:
            await session.refresh(run, ["schedule"])
            caller = run.schedule
        # The agent can change owner or turn private after the person asked for the task.
        if caller.agent and not caller.agent.is_visible_to(caller.account):
            owner = await session.get(Account, caller.agent.owner_id)
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE.format(owner=owner.username))
        output = await Chat.run_task(agent_id=caller.agent_id, task=task, item=item)
        if not output.is_done:
            raise FatalError(output.answer)
        # A task for a room has its conversation only when it has something to tell there:
        # a report, or the answer that a person who retried it waits for.
        if self._has_room and (output.has_report or run.retry_from):
            await self.open_conversation(outcome=output.summary)
        # A schedule starts the run outside any turn, so the chat holds no call that names
        # this run. The task and the item in the result tell the agent which ask the answer
        # is for.
        return {
            "task": task,
            "item": item,
            "answer": output.answer,
            "summary": output.summary,
            "has_report": output.has_report,
        }

    @classmethod
    async def list_tasks(cls, runs: Sequence[Run]) -> dict[str, dict[str, str | None]]:
        """The task and the item of each run of this workflow in ``runs``, from its input,
        by run id. A run whose input DBOS no longer keeps has none."""
        inputs = await Run.list_inputs([run.id for run in runs if run.kind == cls.kind])
        # A run that started before RunTask took an item has no item in its input.
        return {
            run_id: {"task": arguments["task"], "item": arguments.get("item")}
            for run_id, arguments in inputs.items()
        }


class DraftAgent(Workflow):
    """Drafts an agent from the job that a person describes. Druks does not save the
    draft. The draft names only enabled skills, only services that an agent can list, and
    a harness, model and access that can run. It keeps the given harness and model when
    they can run with the drafted access. A choice that cannot run becomes the given one,
    or else the first that can."""

    async def run(self, prompt: str, harness: str, model: str, is_private: bool) -> dict:
        session = db_session()
        choices = []
        catalogs = await ProviderCatalog.list_all(session, self.account)
        planned = {catalog.provider for catalog in catalogs if catalog.billing == "subscription"}
        for catalog in catalogs:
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
                        await Agent.check_harness(session, candidate.harness, candidate.model)
                        config = await candidate.get_config(session)
                    except (HarnessError, ValidationError):
                        continue
                    billing = "subscription" if config.subscription else "api_key"
                    # A plan with no list of its own runs the models of the shared list.
                    if catalog.billing != billing and (
                        billing == "api_key" or catalog.provider in planned
                    ):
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
            for sign_in in await list_sign_ins(session, self.account)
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
        await Agent.check_harness(session, choice["harness"], choice["model"])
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
    """Reviews the conversation's messages from the last review up to ``until_message_id``,
    and proposes at most one change to the agent's lessons. Returns the proposal's id.

    The starter passes ``until_message_id``, so a recovered run reads the same messages as
    the agent call that it resumes. The run belongs to the default account, and only that
    account sees it: its prompt holds the conversation."""

    async def run_multistep(self, conversation_id: str, until_message_id: str) -> str | None:
        # The reviews of a conversation take turns, so each one reads the mark that the one
        # before it stored.
        async with lock(f"chat:{conversation_id}:review"):
            return await self.propose(conversation_id, until_message_id)

    @step
    async def propose(self, conversation_id: str, until_message_id: str) -> str | None:
        """Store the proposal with the reply that asks about it. A turn can end during the
        model call, so the newest reply is read again under the lock of the turns."""
        session = db_session()
        conversation = await session.get(Conversation, conversation_id)
        if not conversation.has_lesson_reviews:
            return
        if (await conversation.get_newest_written_message(session)).asks:
            return
        until = await session.get(Message, until_message_id)
        reviewed_messages, new_messages = await conversation.list_messages_for_review(
            session, until
        )
        if not any(message.role == MessageRole.USER for message in new_messages):
            return
        agent = conversation.agent
        lessons = await Lesson.list_for_agent(session, agent)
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
                for lesson in await Lesson.list_for_agent(
                    session, agent, states=(LessonState.UNSENT, LessonState.PROPOSED)
                )
                if lesson.state == LessonState.PROPOSED
                or lesson.corrected_by == conversation.account_id
            ],
            declined_rules=[
                lesson.text
                for lesson in await Lesson.list_for_agent(
                    session, agent, states=(LessonState.WITHDRAWN, LessonState.DECLINED)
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
        outside_read = None
        if text:
            outside_read = await Conversation.get_outside_read(
                session, [*reviewed_messages, *new_messages]
            )
        lesson = None
        async with lock(f"chat:{conversation.id}:delivery"), atomic():
            newest = await conversation.get_newest_written_message(session)
            if newest.asks:
                logger.info(
                    "The review of conversation %s stores nothing: reply %s asks the person.",
                    conversation.id,
                    newest.id,
                )
                return
            conversation.reviewed_message_id = until.id
            if text:
                try:
                    lesson = await Lesson.propose(
                        session,
                        agent_id=agent.id,
                        text=text,
                        corrected_by=conversation.account_id,
                        conversation_id=conversation.id,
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
                await service.ask_about_lesson(session, conversation, lesson)
        if lesson:
            await service.publish(conversation.id, {"type": "messages"})
            return lesson.id


@DBOS.workflow(name=LESSON_REVIEW_WORKFLOW)
async def start_review(conversation_id: str, until_message_id: str) -> None:
    """DBOS runs this when the conversation stayed quiet: ``service.queue_review`` delays
    it. The start names no account, so the review runs as the default account."""
    options = StepOptions(name="chat.lesson_review.read")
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
