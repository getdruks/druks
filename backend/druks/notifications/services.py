import contextlib

from dbos import DBOS
from pydantic_core import to_json
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.chat.constants import CLICK_ANSWER_MESSAGE
from druks.chat.forms import get_answer
from druks.chat.models import Conversation
from druks.chat.service import deliver
from druks.durable.enums import RunState
from druks.durable.exceptions import ArtifactContentMissing
from druks.durable.models import Artifact, Run
from druks.durable.reads import read_ask
from druks.durable.schemas import get_display_label
from druks.exceptions import ObjectNotFound
from druks.notifications.constants import (
    ACCOUNT_ONLY_MESSAGE,
    APPROVER_ONLY_MESSAGE,
    EDIT_FIELD_PREFIX,
    NOTE_FIELD,
    NOTE_REQUIRED_MESSAGE,
    OWNER_ONLY_MESSAGE,
    QUESTION_FIELD_PREFIX,
    TEAM_ONLY_MESSAGE,
)
from druks.notifications.exceptions import (
    AlreadyAcknowledgedError,
    AnswerNotAllowedError,
    InvalidChoiceError,
    StaleRoundError,
    UnknownTokenError,
)
from druks.notifications.models import Notification
from druks.registry import get_app
from druks.teams.models import Team
from druks.ui.blocks import iter_parts
from druks.ui.page import get_route_path, list_route_parameters


async def get_rendered_ask(session: AsyncSession, run: Run) -> dict:
    """The ask that ``run`` waits on, as the content of its notification. The blocks are the
    ask in order. The body is their text form. Each action is a control that a click can
    send. Delivery makes its button. Each field is an input for a reply field that the gate
    takes: one for each question, one for each text that the person can edit, and one for
    the note. The blocks hold each such text too, for a channel with no inputs."""
    # The workflows import this module. Thus this import cannot be at the top.
    from druks.workflows import AskReply  # noqa: PLC0415

    ask = await read_ask(session, run)
    # An external ask has no questions, controls or artifact. Only this branch thus reads them.
    if ask["presentation"] == "in_app":
        blocks = [ui.Markdown(f"# {ask['label']}")]
        context = ask.get("context", "")
        if stack := ui.Stack.from_context(context):
            # A link names a page or a subject of the run's app. A channel needs its
            # address. The address replaces the page or the subject. The stored
            # link thus names one destination. A Workflow file has no app, so no page.
            if run.app:
                pages = get_app(run.app).pages()
                for link in iter_parts(stack.blocks, ui.Link):
                    if address := link.get_address(run.app, pages):
                        link.url, link.page, link.arguments, link.subject = address, "", {}, None
            blocks += stack.blocks
        elif context:
            blocks.append(ui.Markdown(context))
        # A channel with no inputs shows a text that the person can edit only here.
        for text in ask.get("editable_texts", []):
            if text["type"] == "markdown":
                blocks.append(ui.Markdown(text["value"]))
            else:
                blocks.append(ui.Text(text["value"]))
        # The inputs of an ``ask`` step show its questions, one at a time. The text above
        # them thus lists none.
        listed = [] if run.input_gate == AskReply.name else ask["questions"]
        for question in listed:
            lines = [question["prompt"]]
            for option in question["options"]:
                mark = " (recommended)" if option.get("recommended") else ""
                lines.append(f"- {option['label']}{mark}")
            blocks.append(ui.Markdown("\n".join(lines)))
        if ask["artifact_id"]:
            artifact = await session.get(Artifact, ask["artifact_id"])
            with contextlib.suppress(ArtifactContentMissing):
                blocks.append(ui.Markdown(await artifact.read_content()))
        actions = [{"id": control["id"], "label": control["label"]} for control in ask["controls"]]
        fields = []
        if "answers" in ask["reply_fields"]:
            for question in ask["questions"]:
                name = f"{QUESTION_FIELD_PREFIX}{question['id']}"
                options = [
                    ui.Option(option["label"], value=option["id"]) for option in question["options"]
                ]
                # A question without options takes the person's own words.
                if options:
                    field = ui.SelectField(name=name, label=question["prompt"], options=options)
                else:
                    field = ui.TextAreaField(name=name, label=question["prompt"])
                fields.append(field.model_dump())
        for text in ask.get("editable_texts", []):
            field = ui.TextAreaField(
                name=EDIT_FIELD_PREFIX + text["name"], label=text["label"], value=text["value"]
            )
            fields.append(field.model_dump())
        if "note" in ask["reply_fields"]:
            fields.append(ui.TextAreaField(name=NOTE_FIELD, label="Note").model_dump())
        return {
            "body": ui.Stack(blocks).to_markdown(),
            # Each subject status keeps the status that the ask read, as the body does.
            "blocks": [block.model_dump(mode="json", by_alias=True) for block in blocks],
            "actions": actions,
            "fields": fields,
            "deep_link": None,
        }
    # A person answers an external ask on its source. It thus has no actions and no fields.
    # Its link is the one that the author of its gate declares.
    return {
        "body": ask["label"],
        "blocks": None,
        "actions": None,
        "fields": None,
        "deep_link": ask.get("url"),
    }


async def create_park_notification(
    session: AsyncSession,
    run: Run,
    subject: dict | None,
    *,
    account_id: str | None = None,
    conversation_id: str | None = None,
    deep_link: str | None = None,
) -> str:
    """Create the notification of the question that ``run`` parked on, for the account
    or in the conversation, and return its id. The card of the run comes before the ask.
    The caller queues its delivery. The notification keeps the run and the time that it
    parked. Druks thus refuses a click on an old button after the run parks again."""
    card = await get_run_card(run)
    rendered = await get_rendered_ask(session, run)
    # An external ask is its label alone, with no blocks.
    first, *rest = rendered["blocks"] or [
        ui.Markdown(rendered["body"]).model_dump(mode="json", by_alias=True)
    ]
    # The card joins the first block of the ask, so that each action keeps its position.
    head = ui.Stack([card, first]).model_dump(mode="json", by_alias=True)
    notification = await Notification.create(
        session,
        account_id=account_id,
        conversation_id=conversation_id,
        reason="gate.parked",
        body=f"{card.to_markdown()}\n\n{rendered['body']}",
        blocks=[head, *rest],
        subject=subject,
        actions=rendered["actions"],
        fields=rendered["fields"],
        run_id=run.id,
        run_parked_at=run.input_requested_at,
        deep_link=rendered["deep_link"] or deep_link,
    )
    return notification.id


async def get_run_card(run: Run) -> ui.Card:
    """The card that opens a message about ``run``: its app as the dashboard names it, or
    the name of a workflow with no app, then what the run is about."""
    title = run.app.replace("_", " ").title() if run.app else get_display_label(run.kind)
    return ui.Card(title=title, description=run.subject_key or "")


async def get_action_request(
    session: AsyncSession, token: str, position: list[int], *, user_id: str, values: dict
) -> dict:
    """The request that a click by ``user_id`` sends for the action at ``position`` in the
    blocks of the notification of ``token``. It holds the notification, and the method, the
    path and the JSON body of the operation's route, as the dashboard sends them. ``values``
    holds the answers in the inputs of the block of the action, keyed by field name. Raises when
    the action cannot run, or when a field refuses its answer."""
    notification = await Notification.get_for_token(session, token)
    if not notification:
        raise UnknownTokenError()
    conversation = None
    if notification.conversation_id:
        conversation = await Conversation.get_locked(session, notification.conversation_id)
        if not conversation.is_active:
            raise AnswerNotAllowedError(
                "This agent was deleted. Start a new chat with another agent."
            )
    action = notification.get_action_at(position)
    if notification.is_acknowledged:
        raise AlreadyAcknowledgedError()
    # The click must be for the round of the notification. The read thus gets the run
    # from the database, not from the identity map.
    run = await session.get(Run, notification.run_id, populate_existing=True)
    if run.state != RunState.PARKED.value or run.input_requested_at != notification.run_parked_at:
        raise StaleRoundError()
    if conversation and user_id != conversation.user_id:
        raise AnswerNotAllowedError(
            "Only the person of this conversation can run its actions. Ask that person "
            "to run this action."
        )
    if not run.workflow:
        raise ObjectNotFound("run", {"id": run.id})
    app = get_app(run.app)
    # The app can lose the route after the run parks.
    operation = app.operations().get(action["operation"])
    if not operation:
        raise InvalidChoiceError(
            f"The app {app.name} has no route for this action at this time. Ask an admin to "
            "add the route to the app again."
        )
    match position:
        case [index, _]:
            # A form keeps the fields that each of its actions sends.
            declared = ui.Form.model_validate(notification.blocks[index]).inputs
        case _:
            # An action keeps its own, alone or in a cell of a table.
            declared = ui.Action.model_validate(action).fields
    fields = [field.model_dump() for field in declared]
    # Each field refuses an answer as it does in a form of the ask, before anything runs.
    get_answer(fields, values)
    # The arguments come first, then the answers, as the dashboard sends them.
    payload = dict(action["arguments"])
    for field in fields:
        value = values.get(field["name"])
        if field["field"] == "number":
            # The dashboard sends the number, whole when it is whole, or null for no number.
            text = (value or "").strip()
            value = None
            if text:
                number = float(text)
                value = int(number) if number.is_integer() else number
        payload[field["name"]] = value
    parameters = list_route_parameters(operation.path)
    # A number is a value even when it is 0. A client removes a segment of one or two dots
    # from a path. Another route then answers. Neither is thus a value.
    if missing_names := [name for name in parameters if payload.get(name) in (None, "", ".", "..")]:
        raise InvalidChoiceError(
            f"This action carries no path value for {', '.join(missing_names)}. Give the "
            "action an argument or a required field with each of these names."
        )
    return {
        "notification": notification,
        "method": operation.method,
        "path": get_route_path(operation.path, payload),
        "body": {name: value for name, value in payload.items() if name not in parameters},
    }


async def get_offered_control(ask: dict, control: str) -> dict:
    """The control that the ask offers under the id ``control``."""
    for offered in ask.get("controls", []):
        if offered["id"] == control:
            return offered
    raise InvalidChoiceError(
        f"The ask offers no control {control!r}. Answer with a control that it offers."
    )


async def check_answerer(session: AsyncSession, run: Run, account_id: str | None) -> Account | None:
    """The account of ``account_id``, when it may answer the ask of ``run``. Raises
    AnswerNotAllowedError when it may not."""
    # Who may answer, for the runs resume route, the answer_gate tool, the respond path of
    # notifications, and Back and Next of an ask step. Only an account that sees the run, as
    # Run.is_visible_to says, answers it. Only the approver answers an ask that names one.
    # Otherwise, only the admin of an app's channel answers a question that a chat on
    # that channel asked. Else only the run's account or an admin answers the question of a
    # run with no subject, which went to that account, also in a chat. Only the team and
    # the admins answer a run of an app that a team lists.
    account = None
    if account_id:
        account = await session.get(Account, account_id)
    conversation = None
    if run.conversation_id:
        conversation = await session.get(Conversation, run.conversation_id)
    # Before the approver: an ask never opens a hidden run to another account.
    if await run.is_hidden_from(account):
        reason = OWNER_ONLY_MESSAGE.format(key=run.subject_key)
        # A link in a message names nobody, so the owner answers in Druks.
        if run_link := run.get_link():
            reason += f" Open it in Druks: {run_link}"
        raise AnswerNotAllowedError(reason)
    if approver := run.input_request.get("approver"):
        if not (account and run.is_answerable_by(account)):
            raise AnswerNotAllowedError(APPROVER_ONLY_MESSAGE.format(approver=approver))
    elif conversation and not conversation.is_answerable_by(account_id):
        raise AnswerNotAllowedError(
            "Only the admin of the number that started this run can answer it. Ask that "
            "admin to answer it."
        )
    workflow = run.workflow
    if not workflow:
        raise ObjectNotFound("run", {"id": run.id})
    # The admin of a number answers the questions of its chats.
    is_asked_of_its_account = not (
        workflow.subject or approver or conversation and conversation.admin_account_id
    )
    is_its_account_or_an_admin = bool(
        account and (account.is_admin or account.id == run.account_id)
    )
    if is_asked_of_its_account and not is_its_account_or_an_admin:
        raise AnswerNotAllowedError(ACCOUNT_ONLY_MESSAGE.format(username=run.account.username))
    # A person with no account is on no team.
    if (
        workflow.app
        and await Team.exists_for_app(session, get_app(workflow.app))
        and not (account and await account.can_use_workflow(workflow))
    ):
        reason = TEAM_ONLY_MESSAGE.format(app=workflow.app)
        if run_link := run.get_link():
            reason += f" Open it in Druks: {run_link}"
        raise AnswerNotAllowedError(reason)
    return account


async def validate_in_app_answer(
    session: AsyncSession,
    run: Run,
    *,
    account_id: str | None,
    control: str,
    answers: dict[str, str],
    edits: dict[str, str],
    note: str,
    has_note_input: bool = False,
) -> dict:
    # The workflows import this module. Thus this import cannot be at the top.
    from druks.workflows import AskReply  # noqa: PLC0415

    # The control must be one that the ask offered. The workflow owns the vocabulary.
    # Druks never reads it from the client. A spoofed control thus cannot change the
    # control flow. The answering account comes from the identity of the caller, never
    # from the client.
    account = await check_answerer(session, run, account_id)
    ask = await run.get_ask()
    offered = await get_offered_control(ask, control)
    if offered["note_required"] and not note.strip():
        # A person who sees the note input writes the note. Elsewhere, an answer replaces
        # it, but not at an ``ask`` step, where an answer is no word on what must change.
        if has_note_input or run.input_gate == AskReply.name:
            raise InvalidChoiceError(NOTE_REQUIRED_MESSAGE)
        if not answers:
            raise InvalidChoiceError(
                f"{control} needs an answer or a note to guide the next plan. Answer a "
                "question, or write a note."
            )
    # Answers can be an offered option id or the operator's own words. Free text is
    # content for the next agent prompt. Druks thus checks only that each question id is
    # in the ask.
    #
    # A blank answer is a client bug. The check strips the answer. The HTTP models
    # normalize whitespace. This validator is also the boundary of a direct call, such
    # as the Slack path.
    asked = {question["id"] for question in ask.get("questions", [])}
    for question_id, answer in answers.items():
        if question_id not in asked:
            raise InvalidChoiceError(
                f"The answer to {question_id!r} matches no open question. Answer only the "
                "questions of the ask."
            )
        if not answer.strip():
            raise InvalidChoiceError(
                f"The answer to {question_id!r} is blank. Write an answer, or remove the "
                "question from the answers."
            )
    reply = {
        "action": control,
        "answers": answers,
        "note": note,
        "answered_by": account.username if account else "",
    }
    # Only Approve saves a text. Each other control leaves the texts as the question showed them.
    if edits and control != "continue":
        raise InvalidChoiceError(
            f"The control {control!r} saves no text. Send 'edits' only with the control 'continue'."
        )
    if edits:
        shown = {text["name"]: text for text in ask.get("editable_texts", [])}
        changes = {}
        for name, value in edits.items():
            if name not in shown:
                raise InvalidChoiceError(
                    f"The question has no text '{name}' to edit. Edit only a text that it shows."
                )
            label, limit = shown[name]["label"], shown[name]["max_length"]
            # The request of the page strips each text, so the check compares stripped texts.
            text = value.strip()
            if not text:
                raise InvalidChoiceError(
                    f"'{label}' is empty. Write its text, then choose Approve again. If the "
                    "message shows no box for it, approve on the page of the question."
                )
            if len(text) > limit:
                raise InvalidChoiceError(
                    f"'{label}' has {len(text)} characters, and it takes {limit} at most. "
                    "Make the text shorter, then choose Approve again."
                )
            if text != shown[name]["value"].strip():
                changes[name] = text
        if changes:
            reply["edits"] = changes
    return reply


async def get_open_notification(
    session: AsyncSession, token: str, *, user_id: str | None
) -> tuple[Notification, Conversation | None, Run | None]:
    """The notification of ``token``, with its conversation and its run, for a click by
    ``user_id`` or for a link, which names nobody. Raises when no notification has the
    token, when the agent of its chat was deleted, when the notification is closed, when
    the round of its run ended, or when the click is not from the person of its chat."""
    notification = await Notification.get_for_token(session, token)
    if not notification:
        raise UnknownTokenError()
    conversation = None
    if notification.conversation_id:
        conversation = await Conversation.get_locked(session, notification.conversation_id)
        if not conversation.is_active:
            raise AnswerNotAllowedError(
                "This agent was deleted. Start a new chat with another agent."
            )
    if notification.is_acknowledged:
        raise AlreadyAcknowledgedError()
    run = None
    if notification.run_id:
        # The notification keeps the round that Druks sent it for. The answer must be for
        # the live round of the run. The read thus gets the run from the database, not from
        # the identity map.
        run = await session.get(Run, notification.run_id, populate_existing=True)
        if (
            run.state != RunState.PARKED.value
            or run.input_requested_at != notification.run_parked_at
        ):
            raise StaleRoundError()
    # A link names nobody. It thus answers no chat.
    if conversation and (not user_id or user_id != conversation.user_id):
        raise AnswerNotAllowedError(
            "Only the person of this conversation can answer it. Ask that person to answer it."
        )
    return notification, conversation, run


async def respond_to_notification(
    session: AsyncSession,
    token: str,
    choice: dict,
    *,
    user_id: str | None,
    account_id: str | None,
    values: dict | None = None,
    has_inputs: bool = False,
) -> Notification:
    """Answer the notification with a click by ``user_id``, whose account is
    ``account_id``, or with a link, which names nobody. In a chat, only its person answers.
    A click on the question of the chat's agent goes to the agent as the person's message.
    So does a click on a run's control that needs more, when its message shows no inputs.
    The chat's channel then has none, or the notification holds none.

    A click carries ``values``, the answers in the inputs of its message keyed by field name.
    A form takes them only when its fields take them. With ``has_inputs``, the click
    comes from a channel that shows a run's inputs. The answers and the note are then
    those of the inputs that the notification holds. When it holds a note input, a
    control that needs a note takes no empty note."""
    notification, conversation, run = await get_open_notification(session, token, user_id=user_id)
    ask = {}
    if run:
        ask = await run.get_ask()
        if ask.get("presentation") != "in_app":
            # A person answers an external gate on its source (a PR review, a ticket
            # comment), through the webhook paths, never through this path. An
            # ask that does not declare in_app takes no answer here either. get_ask
            # dispatches on the same declared key.
            raise InvalidChoiceError("This notification is informational. Answer it on its source.")
    elif not conversation or not (notification.actions or notification.fields):
        # Without a run, only the question of a chat's agent takes an answer.
        raise InvalidChoiceError(
            "This notification takes no answer. Answer only a notification that offers a "
            "choice or a field."
        )
    control = choice["control"]
    if conversation:
        # Druks checks the answers before the claim. A wrong answer thus leaves the form open.
        if not run and notification.fields:
            answer = get_answer(notification.fields, values or {})
        else:
            answer = notification.get_action(control)["label"]
        if not run or (
            not (conversation.channel.has_inputs and notification.fields)
            and ((await get_offered_control(ask, control))["note_required"] or ask["questions"])
        ):
            # A click on the agent's question goes to the chat's agent as the person's
            # message. So does a click on a control that needs more, from a message with no
            # inputs.
            if not await notification.mark_acknowledged():
                raise AlreadyAcknowledgedError()
            await conversation.create_message(session, answer)
            await session.commit()
            await DBOS.start_workflow_async(deliver, conversation.id)
            return notification
        # The person of the chat answers its run as the chat's account.
        account_id = conversation.account_id
    answers, note = choice.get("answers", {}), choice.get("note", "")
    edits = {}
    has_note_input = False
    if has_inputs:
        names = [field["name"] for field in notification.fields or []]
        if control == "continue":
            # A channel can leave an empty input out of a click, so a text that the click
            # lacks is empty. The answer that the message kept is the text of the question.
            edits = {
                name.removeprefix(EDIT_FIELD_PREFIX): values.get(name, "")
                for name in names
                if name.startswith(EDIT_FIELD_PREFIX)
            }
        values = notification.get_values(values)
        answers = {
            name.removeprefix(QUESTION_FIELD_PREFIX): value
            for name in names
            if name.startswith(QUESTION_FIELD_PREFIX) and (value := values.get(name, "").strip())
        }
        has_note_input = NOTE_FIELD in names
        if has_note_input:
            note = values.get(NOTE_FIELD, "").strip()
    resume_payload = await validate_in_app_answer(
        session,
        run,
        account_id=account_id,
        control=control,
        answers=answers,
        edits=edits,
        note=note,
        has_note_input=has_note_input,
    )
    # Claim first. After the run resumes, close_notifications closes each message of the
    # question that is still open. This one must show the click instead.
    if not await notification.mark_acknowledged():
        raise AlreadyAcknowledgedError()
    if not await run.resume(**resume_payload):
        # An answer from another place took the round, so this message closes.
        raise StaleRoundError()
    if notification.conversation_id:
        await conversation.create_message(
            session,
            CLICK_ANSWER_MESSAGE.format(run=run.id, answer=to_json(resume_payload).decode()),
            is_internal=True,
        )
    return notification
