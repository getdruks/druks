import json
from contextlib import suppress
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode

import httpx2
from dbos import DBOS
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from githubkit.exception import RequestFailed
from pydantic import AwareDatetime, StringConstraints
from slack_sdk.errors import SlackApiError

from druks.accounts.context import current_conversation_id
from druks.accounts.dependencies import (
    current_account,
    current_admin_account,
    current_session_account,
)
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.api.dependencies import SessionDep
from druks.app_server.routes import refuse_settings_without_app_server
from druks.apps.exceptions import InvalidSettingsError
from druks.durable.reads import list_active_runs_for_conversation
from druks.durable.schemas import ActiveRunResponse
from druks.harnesses.connections import connect_key, connect_subscription, connect_token
from druks.harnesses.exceptions import ConnectError, KeyCheckError
from druks.harnesses.providers import AnthropicProvider, OpenAiProvider, get_provider
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.registry import app_registry, service_registry
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.sandbox.exceptions import SandboxUploadError
from druks.services.exceptions import OauthPageError
from druks.services.microsoft import MicrosoftError
from druks.settings import get_settings
from druks.user_settings.models import SettingsOverride
from druks.user_settings.reads import list_app_setting_fields

from .blocks import parse_blocks
from .channels.whatsapp.exceptions import NumberNotOnWhatsAppError, WahaError
from .constants import QUESTION_LIMIT
from .dependencies import current_conversation, require_regular_conversation
from .enums import ConversationKind, MessageState
from .exceptions import (
    ChannelHasNoThreadsError,
    ChannelStartsNoConversationsError,
    ChatSandboxGone,
    FileNotInThreadError,
    FormError,
    ReminderError,
)
from .forms import parse_fields
from .models import Conversation, Message, Reminder
from .schemas import (
    Choice,
    ConversationDetailResponse,
    ConversationResponse,
    MessageResponse,
    ReminderResponse,
    RunStatusResponse,
    TaskService,
    TaskSetting,
)
from .service import (
    accept_browser_card,
    blocks_key,
    cancel_turn,
    deliver,
    publish,
    question_key,
    upload_file,
    write_model_message,
)
from .workflows import RunTask, wait_for_sign_in

router = APIRouter()


@router.get(
    "/conversations",
    operation_id="list_conversations",
    tags=["agent", "bot"],
    response_model=list[ConversationResponse],
    response_model_by_alias=True,
)
async def list_conversations(
    session: SessionDep, account: Account = Depends(current_account)
) -> list[Conversation]:
    """Your conversations, newest first. A group has a thread_id. Its title names the
    group. A number's admin also gets the direct chats of everyone who wrote to the number.
    A person has a direct chat only after they wrote."""
    return await Conversation.list_for_account(session, account)


@router.post(
    "/conversations",
    status_code=201,
    response_model=ConversationDetailResponse,
    response_model_by_alias=True,
)
async def create_conversation(
    session: SessionDep,
    body: Annotated[str, Body(embed=True)],
    agent_id: Annotated[str | None, Body(alias="agentId", min_length=1)] = None,
    account: Account = Depends(current_session_account),
) -> Conversation:
    """A new conversation. With an agent id, the agent answers it instead of the Bot."""
    if not body.strip():
        raise HTTPException(422, "Write a message.")
    if agent_id:
        await Agent.get_for_account(session, agent_id, account)
    conversation = await Conversation.create(
        session, account_id=account.id, body=body, agent_id=agent_id
    )
    await session.commit()
    await DBOS.start_workflow_async(deliver, conversation.id)
    await session.refresh(
        conversation,
        [
            "messages",
            "message_count",
            "active_message_id",
            "last_message_at",
            "agent",
            "cost_usd",
        ],
    )
    return conversation


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationDetailResponse,
    response_model_by_alias=True,
)
async def get_conversation(
    conversation_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> Conversation:
    conversation = await Conversation.get_for_account(
        session, conversation_id, account, include_deleted=True
    )
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    await session.refresh(conversation, ["cost_usd", "messages"])
    return conversation


@router.post("/conversations/{conversation_id}/read", status_code=204)
async def mark_read(
    conversation_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    """The person opened the chat. A workflow that finished for the chat thus leaves
    Updates in the Inbox."""
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    await Notification.mark_results_read(session, account, conversation.id)


@router.get(
    "/conversations/{conversation_id}/active-runs",
    response_model=list[ActiveRunResponse],
    response_model_by_alias=True,
)
async def list_active_runs(
    conversation_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> list[ActiveRunResponse]:
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    return await list_active_runs_for_conversation(session, conversation.id)


@router.get(
    "/conversations/{conversation_id}/statuses",
    response_model=list[RunStatusResponse],
    response_model_by_alias=True,
)
async def list_statuses(
    conversation_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> list[RunStatusResponse]:
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    statuses = []
    for status, run in await Notification.list_statuses(session, conversation.id):
        stack = await status.draw(run)
        statuses.append(
            RunStatusResponse(
                id=status.id,
                run=run.id,
                app=run.workflow.app if run.workflow else None,
                blocks=stack.blocks,
                started_at=await run.get_first_started_at(),
            )
        )
    return statuses


@router.patch(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
    response_model_by_alias=True,
)
async def set_conversation_pinned(
    conversation_id: str,
    session: SessionDep,
    is_pinned: Annotated[bool, Body(embed=True)],
    account: Account = Depends(current_session_account),
) -> Conversation:
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    conversation.is_pinned = is_pinned
    await session.commit()
    await session.refresh(conversation)
    return conversation


@router.post(
    "/conversations/{conversation_id}/messages",
    operation_id="create_message",
    status_code=202,
    response_model=MessageResponse,
    response_model_by_alias=True,
)
async def create_message(
    conversation_id: str,
    session: SessionDep,
    body: Annotated[str, Body(embed=True)],
    account: Account = Depends(current_session_account),
) -> Message:
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    if not body.strip():
        raise HTTPException(422, "Write a message.")
    if conversation.kind == ConversationKind.SCHEDULE:
        raise HTTPException(409, "A schedule reports in this chat. Write in another chat.")
    if conversation.kind == ConversationKind.PREVIEW:
        raise HTTPException(
            409, "Send this preview's message from the agent editor with its draft."
        )
    message = await conversation.create_message(session, body)
    await session.commit()
    await publish(conversation.id, {"type": "messages"})
    await DBOS.start_workflow_async(deliver, conversation.id)
    return message


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/retry",
    status_code=202,
    response_model=MessageResponse,
    response_model_by_alias=True,
)
async def retry_message(
    conversation_id: str,
    message_id: str,
    session: SessionDep,
    account: Account = Depends(current_session_account),
) -> Message:
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    original_message = await conversation.get_message(session, message_id)
    if conversation.kind == ConversationKind.PREVIEW:
        raise HTTPException(
            409, "Send this preview's message from the agent editor with its draft."
        )
    if not original_message:
        raise HTTPException(404, "Message not found.")
    if original_message.state not in (
        MessageState.FAILED,
        MessageState.INTERRUPTED,
        MessageState.CANCELLED,
    ):
        raise HTTPException(
            409,
            f"The message is {original_message.state}. Send again only a failed, "
            "interrupted, or cancelled message.",
        )
    message = await conversation.create_message(
        session,
        original_message.body,
        file=original_message.file,
        is_internal=original_message.is_internal,
    )
    await session.commit()
    await publish(conversation.id, {"type": "messages"})
    await DBOS.start_workflow_async(deliver, conversation.id)
    return message


@router.post("/conversations/{conversation_id}/cancel", status_code=204)
async def cancel(
    conversation_id: str,
    session: SessionDep,
    message_id: Annotated[str, Body(embed=True, alias="messageId")],
    account: Account = Depends(current_session_account),
) -> None:
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    message = await conversation.get_message(session, message_id)
    if not message:
        raise HTTPException(404, "Message not found.")
    with suppress(ChatSandboxGone):
        await cancel_turn(session, conversation, message)
    await DBOS.start_workflow_async(deliver, conversation.id)


@router.get("/thread", operation_id="read_thread", tags=["agent", "bot"])
async def read_thread(session: SessionDep) -> list[dict]:
    """Read the thread of the conversation this call comes from: its newest 200
    messages, oldest first. Each one has ts, user_id, user_name, text, and files, with
    each file's id, name, and content_type. It also has is_from_you (you wrote it) and
    is_from_user (the person you answer wrote it). chat_read_file reads one of the
    files. In a direct message, only the thread that Druks started for a workflow is
    a thread that this tool reads."""
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(
            409, "This tool reads a channel conversation's thread. Call it from one."
        )
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    if not conversation.channel:
        raise HTTPException(409, "A web conversation has no thread.")
    try:
        return await conversation.channel.read_thread(session, conversation)
    except ChannelHasNoThreadsError as error:
        raise HTTPException(409, str(error)) from error
    except (
        SlackApiError,
        RequestFailed,
        WahaError,
        MicrosoftError,
        httpx2.HTTPStatusError,
    ) as error:
        raise HTTPException(502, str(error)) from error


@router.get("/thread/files/{file_id}", operation_id="read_file", tags=["agent", "bot"])
async def read_file(session: SessionDep, file_id: str) -> dict:
    """Read a file on the thread of the conversation this call comes from, by the id
    chat_read_thread lists. Druks puts the file in your workspace. The answer is its
    path, name, and content_type. Open the path to read it."""
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(
            409, "This tool reads a channel conversation's thread. Call it from one."
        )
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    if not conversation.channel:
        raise HTTPException(409, "A web conversation has no thread.")
    try:
        content, name, content_type = await conversation.channel.download_file(
            session, conversation, file_id
        )
    except ChannelHasNoThreadsError as error:
        raise HTTPException(409, str(error)) from error
    except FileNotInThreadError as error:
        raise HTTPException(404, str(error)) from error
    except (SlackApiError, RequestFailed, WahaError) as error:
        raise HTTPException(502, str(error)) from error
    try:
        path = await upload_file(session, conversation, file_id, name, content)
    except SandboxUploadError as error:
        raise HTTPException(502, str(error)) from error
    return {"path": path, "name": name, "content_type": content_type}


@router.put("/thread/tag", operation_id="require_tag", status_code=204, tags=["agent"])
async def require_tag(
    session: SessionDep,
    is_required: Annotated[
        bool, Body(embed=True, description="True to require a tag, false to stop requiring one.")
    ],
) -> None:
    """Require a tag from the person in the thread of the conversation this call comes
    from, or stop requiring one. A tag is required until the person asks otherwise,
    except in the thread that Druks made for a workflow of the person.
    While none is required, their untagged replies in the thread reach the agent that
    owns the thread. Everyone else in the thread still tags the bot."""
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(
            409, "This tool sets a channel conversation's thread. Call it from one."
        )
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    if not conversation.thread_id:
        raise HTTPException(409, "This conversation has no thread. Every message reaches you.")
    await conversation.set_tag_required(session, is_required)
    await session.commit()


@router.put("/question", operation_id="ask", status_code=204, tags=["agent"])
async def ask(
    session: SessionDep,
    question: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=QUESTION_LIMIT),
        Body(description="The question, as the person reads it."),
    ],
    choices: Annotated[
        list[Choice],
        Body(
            default_factory=list,
            max_length=4,
            description="Two to four choices, in the order to show them.",
        ),
    ],
    fields: Annotated[
        str, Body(description="The fields of a form, as one Python list of field calls.")
    ] = "",
) -> None:
    """Ask one question of the person in the conversation that this call comes from. The
    question has two to four choices, or a form of fields. Give choices or fields, not
    both. Give each choice a short label. When the label alone does not say what the
    choice means, give the choice a description of one line. Druks sends the question
    after your reply, when your turn ends. The web chat shows the choices as a numbered
    list, each with its description. Its last row is Other, where the person writes an
    answer of their own. A channel with buttons shows a button for each label.
    The web chat and a channel with inputs show an input for each field and a
    Submit button. Elsewhere the choices, each with its description, or the
    fields, are a numbered list. The person answers in their own words. In Slack and
    Teams, Druks checks a form's answers against its fields. In the web chat, the browser
    checks that each required field has an answer. Druks does not check the answers again.
    Write the fields as one Python list of TextField, TextAreaField, NumberField, SelectField,
    MultiSelectField, RadioField, and CheckboxField calls of druks.ui. Give each argument
    by its druks.ui name, except the label of an Option, as in [TextField(name="title",
    label="Title"), SelectField(name="where", label="Where", options=[Option("Staging",
    value="staging")])]. Druks reads the fields and runs no code. A form takes no
    SecretField, UploadField, or MultiUploadField. Make this your last tool call. Write any
    reply after it. The text before it stays your notes. Do not repeat the question, its
    choices, or its fields in the reply. Then end your turn. Do not wait for the answer.
    The person's answer reaches you as their next message. It is the label of their choice,
    their answers with one line for each field, or what they write instead. A second call
    in the turn replaces the question."""
    if bool(choices) == bool(fields):
        raise HTTPException(422, "Give choices or fields. Give only one of them.")
    if len(choices) == 1:
        raise HTTPException(422, "Give two to four choices.")
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(409, "This tool asks in a conversation. Call it from one.")
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    message = await conversation.get_unanswered_message(session)
    if not message or message.state != MessageState.DELIVERED:
        raise HTTPException(409, "No turn runs in this conversation. Call it during a turn.")
    form = []
    if fields:
        try:
            form = parse_fields(fields)
            if conversation.channel:
                conversation.channel.validate_fields(form)
        except FormError as error:
            raise HTTPException(422, str(error)) from error
    await get_client().set(
        question_key(conversation.id, message.id),
        json.dumps(
            {
                "question": question,
                "choices": [choice.model_dump() for choice in choices],
                "fields": form,
            }
        ),
        ex=SANDBOX_HOST_LEASE_SECONDS,
    )


@router.put("/blocks", operation_id="show", status_code=204, tags=["agent"])
async def show(
    session: SessionDep,
    blocks: Annotated[
        str,
        Body(embed=True, description="The blocks, as one Python list of druks.ui block calls."),
    ],
) -> None:
    """Show druks.ui blocks, such as a chart, an image, a table, or a grid of facts, in your
    reply. The reply goes to the person in the conversation that this call comes from.
    Druks sends the blocks after your reply's text, in the same message, when your turn
    ends. Write the blocks as one Python list of druks.ui block calls, as app pages write
    them, such as [Chart(kind="bar", title="Builds this week", categories=["Mon", "Tue"],
    series=[ChartSeries(label="Builds", points=[4, 7])])]. Call each block by its bare name
    or with the ui. prefix. Call each part of a block, such as Fact, Metric, TableRow, or
    StatusValue, the same way. Give each argument by its druks.ui name. Where druks.ui
    takes an argument without its name, you can leave the name out, as in
    Fact("Owner", "Ana"). A fact, a metric, or a table cell takes a string or a number as
    its value. Druks reads the blocks and runs no code. A reply runs no operation and does
    not change after Druks sends it. It takes no Form, Action, GateControls, or
    SubjectStatus, and no subject=, page=, or follows=. When Druks refuses the blocks, the
    answer says why. Correct them and call again. A second call in the turn replaces the
    blocks. Slack, Teams, and the web chat draw the blocks. Other channels show their text
    form. With chat_ask in the same turn, the person gets one message: your text, the
    blocks, then the question. Call it before you write your reply. Write the reply after
    your last tool call. The text before it stays your notes. Do not repeat the blocks in
    the reply."""
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(409, "This tool shows blocks in a conversation. Call it from one.")
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    message = await conversation.get_unanswered_message(session)
    if not message or message.state != MessageState.DELIVERED:
        raise HTTPException(409, "No turn runs in this conversation. Call it during a turn.")
    await get_client().set(
        blocks_key(conversation.id, message.id),
        json.dumps(parse_blocks(blocks)),
        ex=SANDBOX_HOST_LEASE_SECONDS,
    )


@router.put("/onboarding/tools", operation_id="connect", tags=["agent"])
async def connect(
    session: SessionDep,
    services: Annotated[
        list[TaskService],
        Body(
            embed=True,
            min_length=1,
            description="The services of the first task, in the order to show them.",
        ),
    ],
    settings: Annotated[
        list[TaskSetting],
        Body(
            default_factory=list,
            description="The settings that a tool of the first task reads, each with the "
            "value that the person chose.",
        ),
    ],
    conversation: Conversation | None = Depends(current_conversation),
) -> list[dict]:
    """Show the tools card of the first task in your reply in Set up Druks. Name each
    service that the task uses by its slug in your instruction. Mark a service required
    when the task cannot run without it. Give each service a purpose of one line, such as
    "Read issues and open pull requests." When a tool of the task reads a setting of its
    app, and the person chose its value, name the setting: the app, the field, and the
    value, in the type of the field. The card shows the setting, and an admin saves it
    there. The answer says for each service whether it is connected now. Druks adds the
    card below your reply when your turn ends. The card ends with Skip the rest and
    Continue, and the person's choice reaches you as their next message. Call this tool
    before you write your reply. Write the reply after your last tool call. Do not list
    the services or the settings in the reply. A second call in the turn replaces the
    services and the settings."""
    if not conversation or conversation.kind != ConversationKind.ONBOARDING:
        raise HTTPException(409, "Only Set up Druks shows the tools card. Call this tool there.")
    if unknown_slugs := [
        service.slug for service in services if service.slug not in service_registry
    ]:
        raise HTTPException(
            422,
            f"These slugs name no service: {', '.join(unknown_slugs)}. Name each service by its "
            "slug in your instruction.",
        )
    overrides = await SettingsOverride.list_by_key(session)
    for setting in settings:
        app = app_registry.get(setting.app)
        fields = await list_app_setting_fields(session, app, overrides=overrides) if app else []
        if setting.field not in [field.name for field in fields if field.type != "secret"]:
            raise HTTPException(
                422,
                f"The app {setting.app} has no setting {setting.field} that the tools card "
                "can show. Name a field of the app's settings, as a tool of the app gives "
                "it. The card shows no secret.",
            )
        try:
            with refuse_settings_without_app_server(app.name):
                checked = await app.check_setting(setting.field, setting.value, is_saving=False)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        # The card compares its own value with the saved one.
        if checked != setting.value:
            raise HTTPException(
                422,
                f"The setting {setting.field} takes {checked!r}, and not {setting.value!r}. "
                "Give the value in the type of the field.",
            )
    return [
        {
            "slug": service.slug,
            "is_connected": await service_registry.get(service.slug).is_connected(),
        }
        for service in services
    ]


@router.post("/tasks", operation_id="run_task", status_code=202, tags=["agent"])
async def run_task(
    task: Annotated[str, Body(description="The task, in words, as the person gave it.")],
    item: Annotated[
        str | None, Body(description="The one thing that this run does the task for, if any.")
    ] = None,
) -> str:
    """Start a run that does a task in a fresh box, and return its run id. As a saved
    agent, you do the task there with your instructions, your model, your skills, and your
    services. The run reports the task and its answer to this chat. A run that a schedule
    starts posts nothing when it has nothing to report. Use it to schedule a task
    that none of your other tools does. Use it also when the person asks for a task to run on its
    own. Do other work yourself."""
    if not current_conversation_id.get():
        raise HTTPException(422, "This call comes from no chat. Start a task from a chat.")
    return await RunTask.start(subject=None, task=task, item=item)


@router.post(
    "/connection/conversations",
    operation_id="start_conversation",
    status_code=201,
    tags=["agent"],
    response_model=ConversationResponse,
    response_model_by_alias=True,
)
async def start_conversation(
    session: SessionDep,
    phone: Annotated[str, Body(description="The person's phone number, with its country code.")],
    name: Annotated[str, Body(description="The person's name, as you call them.")],
) -> Conversation:
    """Start a chat with a person on the number this call comes from. Then your reminders
    reach them. Druks sends nothing until a reminder does."""
    conversation_id = current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(409, "Call this tool from a chat with the Bot's number.")
    conversation = await Conversation.get_or_none(session, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    if not conversation.channel:
        raise HTTPException(409, "A web conversation has no number to start a chat on.")
    try:
        started_conversation = await conversation.channel.start_conversation(
            session, conversation, phone=phone, name=name
        )
    except ChannelStartsNoConversationsError as error:
        raise HTTPException(409, str(error)) from error
    except NumberNotOnWhatsAppError as error:
        raise HTTPException(422, str(error)) from error
    except WahaError as error:
        raise HTTPException(502, str(error)) from error
    await session.commit()
    await session.refresh(started_conversation)
    return started_conversation


@router.post(
    "/reminders",
    operation_id="create_reminder",
    dependencies=[Depends(require_regular_conversation)],
    status_code=201,
    tags=["agent", "bot"],
    response_model=ReminderResponse,
    response_model_by_alias=True,
)
async def create_reminder(
    session: SessionDep,
    body: Annotated[str, Body(description="The words to send, as the person wants them.")],
    conversation_id: Annotated[
        str,
        Body(
            description="Where to send: a conversation from chat_list_conversations, or a "
            "chat you start with chat_start_conversation for someone who has none. Leave it "
            "out to send in this chat."
        ),
    ] = "",
    send_at: Annotated[
        datetime | None, Body(description="When to send once. A time with no offset is local.")
    ] = None,
    delay_seconds: Annotated[
        int, Body(description='How long from now to send once, such as 300 for "in 5 minutes".')
    ] = 0,
    cron: Annotated[str, Body(description="A cron to send again and again, local time.")] = "",
    account: Account = Depends(current_account),
) -> Reminder:
    """Send a message in a conversation once, at send_at or delay_seconds from now, or
    again and again on a cron. Give exactly one of the three. Druks sends the body word
    for word at its first check after the reminder is due. It checks every minute. Local
    time is the timezone that each turn opens with. The answer's nextSendAt is local.
    Tell the person that time as it is. When Druks refuses a time, ask the person rather
    than pick another. Never make a reminder to test the time."""
    conversation_id = conversation_id or current_conversation_id.get()
    if not conversation_id:
        raise HTTPException(422, "This call comes from no chat. Give conversation_id.")
    conversation = await Conversation.get_for_account(session, conversation_id, account)
    if not conversation:
        raise HTTPException(404, "Conversation not found. Choose one from chat_list_conversations.")
    if conversation.kind == ConversationKind.PREVIEW:
        raise HTTPException(409, "A reminder cannot send to a preview.")
    try:
        reminder = Reminder.create(
            session,
            conversation,
            account,
            body=body,
            send_at=send_at,
            delay_seconds=delay_seconds,
            cron=cron,
        )
    except ReminderError as error:
        raise HTTPException(422, str(error)) from error
    await session.commit()
    await session.refresh(reminder)
    return reminder


@router.get(
    "/reminders",
    operation_id="list_reminders",
    tags=["agent", "bot"],
    response_model=list[ReminderResponse],
    response_model_by_alias=True,
)
async def list_reminders(
    session: SessionDep, account: Account = Depends(current_account)
) -> list[Reminder]:
    """Your reminders, newest first: each one's conversation, body, cron, and next time."""
    return await Reminder.list_for_account(session, account.id)


@router.delete(
    "/reminders/{reminder_id}",
    operation_id="cancel_reminder",
    status_code=204,
    tags=["agent", "bot"],
)
async def cancel_reminder(
    session: SessionDep,
    reminder_id: Annotated[str, Path(description="A reminder from chat_list_reminders.")],
    account: Account = Depends(current_account),
) -> None:
    """Stop one of your reminders. What it already sent stays in the conversation."""
    reminder = await Reminder.get_for_account(session, reminder_id, account.id)
    if not reminder:
        raise HTTPException(404, "Reminder not found.")
    await session.delete(reminder)
    await session.commit()


@router.patch(
    "/reminders/{reminder_id}", response_model=ReminderResponse, response_model_by_alias=True
)
async def change_reminder(
    session: SessionDep,
    reminder_id: str,
    send_at: AwareDatetime | None = Body(None, alias="sendAt"),
    cron: str = Body(""),
    account: Account = Depends(current_account),
) -> Reminder:
    """Change when one of your reminders sends: once at sendAt, or again and again on cron."""
    reminder = await Reminder.get_for_account(session, reminder_id, account.id)
    if not reminder:
        raise HTTPException(404, "Reminder not found.")
    try:
        reminder.change(send_at=send_at, cron=cron)
    except ReminderError as error:
        raise HTTPException(422, str(error)) from error
    await session.commit()
    await session.refresh(reminder)
    return reminder


@router.get("/onboarding/model/sign-ins/anthropic")
async def sign_in_with_claude(
    account: Account = Depends(current_session_account),
) -> RedirectResponse:
    """Start the person's Claude sign-in from the model card, and open claude.ai."""
    try:
        challenge = await AnthropicProvider.start_sign_in(account.id)
    except ConnectError as error:
        raise OauthPageError(str(error), status_code=422) from error
    return RedirectResponse(challenge["authorize_url"], status_code=302)


@router.post(
    "/onboarding/model/sign-ins/anthropic/code",
    status_code=204,
    operation_id="finish_claude_sign_in",
)
async def finish_claude_sign_in(
    session: SessionDep,
    code: Annotated[str, Body(embed=True)],
    account: Account = Depends(current_session_account),
) -> None:
    """Connect the person's Claude plan with the code that claude.ai shows. A code that
    fails keeps the sign-in, so the person can paste again."""
    sign_in = await AnthropicProvider.get_sign_in(account.id)
    if not sign_in:
        raise _refuse_field("code", "This sign-in ended. Sign in with Claude again.")
    try:
        completed = await AnthropicProvider.complete_connection(
            flow_id=sign_in["flow_id"], pasted=code, is_single_use=False
        )
    except ConnectError as error:
        raise _refuse_field("code", str(error)) from error
    if not account.is_default:
        await account.update_preferences(chat_subscription=AnthropicProvider.id)
    await connect_subscription(session, AnthropicProvider(), account, completed)
    await AnthropicProvider.end_sign_in(account.id)
    if conversation_id := await write_model_message(session, account.id):
        await DBOS.start_workflow_async(deliver, conversation_id)


@router.post(
    "/onboarding/model/sign-ins/anthropic/token", status_code=204, operation_id="paste_claude_token"
)
async def paste_claude_token(
    session: SessionDep,
    token: Annotated[str, Body(embed=True)],
    account: Account = Depends(current_session_account),
) -> None:
    """Connect the person's Claude plan with a setup token, on an installation that signs
    in with one."""
    try:
        await connect_token(session, AnthropicProvider(), account, token)
    except ConnectError as error:
        raise _refuse_field("token", str(error)) from error
    if not account.is_default:
        await account.update_preferences(chat_subscription=AnthropicProvider.id)
    if conversation_id := await write_model_message(session, account.id):
        await DBOS.start_workflow_async(deliver, conversation_id)


@router.post(
    "/onboarding/model/sign-ins/openai", status_code=204, operation_id="sign_in_with_chatgpt"
)
async def sign_in_with_chatgpt(
    session: SessionDep, account: Account = Depends(current_session_account)
) -> None:
    """Start the person's ChatGPT sign-in with a device code, and the workflow that waits
    for it."""
    onboarding = await Conversation.get_onboarding(session, account.id)
    if not onboarding:
        raise HTTPException(404, "This account has no Set up Druks.")
    try:
        challenge = await OpenAiProvider.start_sign_in(account.id)
    except ConnectError as error:
        raise HTTPException(422, str(error)) from error
    await DBOS.start_workflow_async(
        wait_for_sign_in,
        account.id,
        challenge["connection_id"],
        onboarding.id,
        challenge["poll_interval"],
    )


@router.delete(
    "/onboarding/model/sign-ins/{provider_id}", status_code=204, operation_id="cancel_sign_in"
)
async def cancel_sign_in(
    provider_id: Literal["anthropic", "openai"],
    account: Account = Depends(current_session_account),
) -> None:
    """End the person's sign-in at the provider, and the flow that it waits on."""
    await get_provider(provider_id).end_sign_in(account.id)


@router.post("/onboarding/model/keys", status_code=204, operation_id="add_model_key")
async def add_model_key(
    session: SessionDep,
    provider: Annotated[Literal["anthropic", "openai"], Body(embed=True)],
    key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), Body(embed=True)],
    account: Account = Depends(current_admin_account),
) -> None:
    """Add the installation's Anthropic or OpenAI key once one call with the key passes.
    A key that fails stores nothing."""
    try:
        await get_provider(provider).check_key(key)
    except KeyCheckError as error:
        raise _refuse_field("provider", str(error)) from error
    await connect_key(session, get_provider(provider), account, key)
    if conversation_id := await write_model_message(session, account.id):
        await DBOS.start_workflow_async(deliver, conversation_id)


@router.post("/onboarding/model/message", status_code=204, operation_id="continue_onboarding")
async def continue_onboarding(
    session: SessionDep,
    chat_subscription: Annotated[Literal["anthropic", "openai"] | None, Body(embed=True)] = None,
    account: Account = Depends(current_session_account),
) -> None:
    """Start the agent's first turn in the person's Set up Druks, when the credential of
    the Chat Bot came from outside the card. Only a teammate's Use this calls it for a
    teammate, so it first stores their choice for their own chats: the provider of a
    subscription of theirs, or None for the team's key."""
    if not account.is_default:
        await account.update_preferences(chat_subscription=chat_subscription)
    if conversation_id := await write_model_message(session, account.id):
        await DBOS.start_workflow_async(deliver, conversation_id)


@router.put(
    "/onboarding/tools/{message_id}/settings", status_code=204, operation_id="save_task_setting"
)
async def save_task_setting(
    message_id: str,
    session: SessionDep,
    app: Annotated[str, Body()],
    field: Annotated[str, Body()],
    account: Account = Depends(current_admin_account),
) -> None:
    """Save a setting that the tools card of the message shows, with the value that the
    card shows, as the settings page of its app saves it."""
    task_settings = []
    message = await session.get(Message, message_id)
    if message and await Conversation.get_for_account(session, message.conversation_id, account):
        task_settings = message.task_settings
    task_setting = next(
        (
            task_setting
            for task_setting in task_settings
            if (task_setting.app, task_setting.field) == (app, field)
        ),
        None,
    )
    named_app = app_registry.get(app)
    if not task_setting or not named_app:
        raise HTTPException(
            404, f"The tools card of this message shows no setting {field} of the app {app}."
        )
    try:
        with refuse_settings_without_app_server(app):
            await named_app.override_setting(field, task_setting.value)
            if problems := await named_app.list_settings_problems():
                raise InvalidSettingsError(app, problems)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/messages/{message_id}/browser-card", operation_id="answer_browser_card")
async def answer_browser_card(
    message_id: str,
    request: Request,
    session: SessionDep,
    account: Account = Depends(current_session_account),
) -> dict | None:
    """Answer the browser card of a reply. With a Ready profile for the card's site, the
    agent of the chat gets the profile for this chat and goes on at once. Else the answer
    opens the sign-in window of the person's own profile, which the click makes when the
    person has none, and the save of that window answers the card again."""
    profile = await accept_browser_card(session, message_id, account)
    if not profile.is_ready:
        query = urlencode({"message": message_id})
        # The person's browser reaches Druks at urls.endpoint. With none set, the Host
        # of this request is its address, the rule of is_same_origin.
        endpoint = get_settings().urls.endpoint.rstrip("/") or str(request.base_url).rstrip("/")
        return {"url": f"{endpoint}/browsers/profiles/{profile.id}/login?{query}"}


def _refuse_field(name: str, message: str) -> RequestValidationError:
    """A refusal that the shell shows on the field ``name`` of the form that sent it."""
    return RequestValidationError([{"type": "value_error", "loc": ("body", name), "msg": message}])
