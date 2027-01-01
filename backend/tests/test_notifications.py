from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import FORM_TEXT
from druks import ui
from druks.accounts.models import Account
from druks.chat.bots.service import request_approval
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.constants import CLICK_ANSWER_MESSAGE
from druks.chat.enums import ConversationSource, MessageRole
from druks.chat.forms import parse_fields
from druks.chat.models import Conversation, Message
from druks.chat.service import deliver
from druks.contrib.software_factory.workflows import Build
from druks.durable import Run
from druks.models import Base
from druks.notifications.clicks import take_choice
from druks.notifications.datastructures import NotificationState
from druks.notifications.exceptions import (
    AlreadyAcknowledgedError,
    AnswerNotAllowedError,
    InvalidChoiceError,
    StaleRoundError,
)
from druks.notifications.models import Notification
from druks.notifications.services import (
    create_park_notification,
    get_rendered_ask,
    respond_to_notification,
)
from druks.teams.models import Team
from druks.testing import configure_app_for_test, make_settings, seed_dbos_status, seed_run
from druks_field_notes.app import FieldNotes
from druks_field_notes.workflows import Summarize
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from uuid_utils import uuid7

_SUBJECT = {"type": "work_item", "id": 1}


async def test_unique_token_collision_raises(druks_db):
    account = await Account.get_or_create(druks_db, "op@example.com")
    first = await Notification.create(
        druks_db, account_id=account.id, reason="r", body="b", subject=_SUBJECT
    )

    duplicate = Notification(
        account_id=account.id,
        reason="r",
        body="b",
        subject=_SUBJECT,
        correlation_token=first.correlation_token,
    )
    druks_db.add(duplicate)
    with pytest.raises(IntegrityError):
        await druks_db.flush()


async def test_only_its_person_reads_a_notification(tmp_path, druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    await Account.get_or_create(druks_db, "other@example.com")
    conversation = await Conversation.create(druks_db, account_id=owner.id, body="Which one?")
    notifications = [
        await Notification.create(druks_db, account_id=owner.id, reason="r", body="b"),
        await Notification.create(
            druks_db, conversation_id=conversation.id, reason="question.asked", body="b"
        ),
    ]
    await druks_db.commit()
    settings = make_settings(tmp_path, identity={"mode": "header", "header": "X-ExeDev-Email"})
    app = configure_app_for_test(settings=settings, authenticated=False)

    with TestClient(app) as client:
        for notification in notifications:
            path = f"/api/notifications/{notification.id}"
            as_owner = client.get(path, headers={"X-ExeDev-Email": "owner@example.com"})
            as_other = client.get(path, headers={"X-ExeDev-Email": "other@example.com"})
            assert (as_owner.status_code, as_other.status_code) == (200, 404)


async def test_the_endpoint_omits_the_token(tmp_path, druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    failed = await Notification.create(
        druks_db, account_id=owner.id, reason="gate.parked", body="bad"
    )
    await failed.mark_failed("DeliveryError: HTTPStatusError")
    await druks_db.commit()
    settings = make_settings(tmp_path, identity={"mode": "header", "header": "X-ExeDev-Email"})
    app = configure_app_for_test(settings=settings, authenticated=False)

    with TestClient(app, headers={"X-ExeDev-Email": "owner@example.com"}) as client:
        one = client.get(f"/api/notifications/{failed.id}")
        assert one.status_code == 200
        assert one.json()["id"] == failed.id
        assert one.json()["state"] == "failed"
        assert one.json()["lastError"] == "DeliveryError: HTTPStatusError"
        assert one.json()["attempts"] == 0
        assert failed.correlation_token not in one.text

        assert client.get("/api/notifications/no-such-id").status_code == 404


async def test_a_member_outside_the_apps_team_reads_none_of_its_notifications(tmp_path, druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    notifications = {}
    for kind in (Summarize.kind, Build.kind):
        run = await seed_run(druks_db, kind=kind)
        notifications[kind] = await Notification.create(
            druks_db, account_id=member.id, reason="gate.parked", body=kind, run_id=run.id
        )

    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        hidden = client.get(f"/api/notifications/{notifications[Summarize.kind].id}")
        shown = client.get(f"/api/notifications/{notifications[Build.kind].id}")

    assert hidden.status_code == 403
    assert shown.status_code == 200


_IN_APP_ASK = {
    "presentation": "in_app",
    "controls": [
        {"id": "approve", "note_required": False},
        {"id": "request_changes", "note_required": True},
    ],
    "questions": [{"id": "q1", "prompt": "which?", "options": [{"id": "a", "label": "A"}]}],
    "reply_fields": ["action", "answers", "note"],
}


async def _parked_notification(druks_db, *, ask=None, run_state="parked"):
    ask = ask or _IN_APP_ASK
    run = Run(
        account_id=(await Account.get_or_create(druks_db, "op@example.com")).id,
        id=str(uuid7()),
        kind=Summarize.kind,
        input_gate="review",
        input_request=ask,
        input_requested_at=Base.utc_now(),
    )
    druks_db.add(run)
    await druks_db.flush()
    await seed_dbos_status(druks_db, run.id, run_state)
    await druks_db.refresh(run, ["subject_key"])
    notification = await Notification.create(
        druks_db,
        account_id=run.account_id,
        reason="gate.parked",
        body="review the plan",
        subject={"type": "notification_probe", "id": 1},
        run_id=run.id,
        run_parked_at=run.input_requested_at,
    )
    return run, notification


APPROVE = {"id": "approve", "label": "Approve"}
REQUEST_CHANGES = {"id": "request_changes", "label": "Request changes"}
# A question's id is any text. One of these ids is the name of the note. Another is the name
# of a question's field.
QUESTIONS = [
    {
        "id": "note",
        "prompt": "Which database?",
        "options": [
            {"id": "postgres", "label": "Postgres", "recommended": True},
            {"id": "mysql", "label": "MySQL"},
        ],
    },
    {
        "id": "question:note",
        "prompt": "Which cache?",
        "options": [{"id": "redis", "label": "Redis"}],
    },
    {"id": "why", "prompt": "Why now?", "options": []},
]
QUESTION_FIELDS = [
    ui.SelectField(
        name="question:note",
        label="Which database?",
        options=[ui.Option("Postgres", value="postgres"), ui.Option("MySQL", value="mysql")],
    ).model_dump(),
    ui.SelectField(
        name="question:question:note",
        label="Which cache?",
        options=[ui.Option("Redis", value="redis")],
    ).model_dump(),
    ui.TextAreaField(name="question:why", label="Why now?").model_dump(),
]
NOTE = ui.TextAreaField(name="note", label="Note").model_dump()


@pytest.mark.parametrize(
    ("reply_fields", "fields"),
    [
        (["action", "answers", "note"], [*QUESTION_FIELDS, NOTE]),
        (["action", "answers"], QUESTION_FIELDS),
        (["action", "note"], [NOTE]),
        (["action"], []),
    ],
    ids=["answers-and-note", "answers", "note", "neither"],
)
async def test_an_approval_offers_every_control_and_an_input_for_each_reply_it_takes(
    druks_db, reply_fields, fields
):
    run, _ = await _parked_notification(
        druks_db, ask={**_IN_APP_ASK, "questions": QUESTIONS, "reply_fields": reply_fields}
    )

    rendered = await get_rendered_ask(druks_db, run)

    assert rendered["actions"] == [APPROVE, REQUEST_CHANGES]
    assert rendered["fields"] == fields


async def _thread_notification(druks_db, *, ask):
    account = await Account.get_or_create(druks_db, "op@example.com")
    conversation = Conversation(
        account_id=account.id,
        source=ConversationSource.SLACK,
        user_id="U1",
        thread_id="C9:1700000000.000100",
    )
    druks_db.add(conversation)
    await druks_db.flush()
    run = Run(
        account_id=account.id,
        id=str(uuid7()),
        kind=Summarize.kind,
        input_gate="review",
        input_request=ask,
        input_requested_at=Base.utc_now(),
        conversation_id=conversation.id,
    )
    druks_db.add(run)
    await druks_db.flush()
    await seed_dbos_status(druks_db, run.id, "parked")
    await druks_db.refresh(run, ["subject_key"])
    notification_id = await create_park_notification(
        druks_db, run, {"type": "notification_probe", "id": 1}, conversation_id=conversation.id
    )
    return run, await druks_db.get(Notification, notification_id)


async def _account_notification(druks_db, *, ask):
    """A run parked on ``ask``, and the notification that its park made for its account."""
    run, _ = await _parked_notification(druks_db, ask=ask)
    notification_id = await create_park_notification(
        druks_db, run, _SUBJECT, account_id=run.account_id
    )
    return run, await druks_db.get(Notification, notification_id)


async def _click(druks_db, notification, choice, *, user="U1", values=None):
    """The click of ``user`` on ``choice`` of the notification, with ``values`` in its inputs."""
    return await take_choice(
        druks_db,
        notification.correlation_token,
        choice,
        user=user,
        account_id=None,
        values=values or {},
        person="Ana",
        escape=str,
    )


@pytest.mark.parametrize(
    "park", [_account_notification, _thread_notification], ids=["account", "chat"]
)
async def test_a_park_keeps_the_whole_ask_every_control_and_its_inputs(druks_db, park):
    _, notification = await park(druks_db, ask={**_IN_APP_ASK, "questions": QUESTIONS})

    # The card of a run with no subject names its app alone.
    assert notification.body == (
        "### Field Notes\n\n"
        "# Review\n\n"
        "Which database?\n- Postgres (recommended)\n- MySQL\n\n"
        "Which cache?\n- Redis\n\n"
        "Why now?"
    )
    assert notification.actions == [APPROVE, REQUEST_CHANGES]
    assert notification.fields == [*QUESTION_FIELDS, NOTE]


@pytest.fixture
def resume_spy(monkeypatch):
    calls = []

    async def _spy(self, **fields):
        calls.append({"id": self.id, **fields})
        return True

    monkeypatch.setattr(Run, "resume", _spy)
    return calls


async def test_respond_resumes_and_marks_acknowledged(druks_db, resume_spy):
    run, notification = await _parked_notification(druks_db)

    await respond_to_notification(
        druks_db,
        notification.correlation_token,
        {"control": "approve", "answers": {"q1": "a"}, "note": ""},
    )

    assert resume_spy == [
        {"id": run.id, "action": "approve", "answers": {"q1": "a"}, "note": "", "answered_by": ""}
    ]
    assert (await druks_db.get(Notification, notification.id)).state == "acknowledged"


@pytest.fixture
def changed_app(monkeypatch):
    """An install changed the app after each question of the test."""
    changed_at = Base.utc_now() + timedelta(hours=1)
    monkeypatch.setattr(FieldNotes, "get_change_since", lambda asked_at: changed_at)


@pytest.mark.parametrize(
    "park", [_account_notification, _thread_notification], ids=["account", "chat"]
)
async def test_the_first_click_after_the_app_changed_tells_the_person(
    druks_db, resume_spy, changed_app, park
):
    _, notification = await park(druks_db, ask=_IN_APP_ASK)
    before = notification.body

    with pytest.raises(AnswerNotAllowedError, match="The app changed since this question. Read"):
        await _click(druks_db, notification, "approve")

    assert resume_spy == []
    await druks_db.refresh(notification)
    assert notification.body == f"The app changed since this question.\n\n{before}"
    assert ui.Stack(notification.blocks).to_markdown().startswith("The app changed since")
    # The person knows now, whether or not an edit put the line in the message.
    _, outcome = await _click(druks_db, notification, "approve")
    assert outcome.startswith("Ana chose Approve.")
    assert [call["action"] for call in resume_spy] == ["approve"]


async def test_the_next_question_after_the_app_changed_shows_the_line(druks_db, changed_app):
    run, notification = await _account_notification(
        druks_db, ask={**_IN_APP_ASK, "questions": QUESTIONS}
    )
    run.input_gate = "ask"
    await druks_db.flush()

    with pytest.raises(AnswerNotAllowedError, match="The app changed"):
        await _click(druks_db, notification, "question:question:note")

    shown, _ = await _click(druks_db, notification, "question:question:note")
    assert shown.body.count("The app changed since this question.") == 1


async def test_the_waiting_runs_leave_out_a_wait_with_no_question(druks_db):
    asks = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request=_IN_APP_ASK,
    )
    silent = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="webhook",
        input_request=_IN_APP_ASK,
    )
    # After an answer to a question, the run waits with no ask.
    silent.input_request = None
    await druks_db.flush()

    assert [run.id for run in await Run.list_waiting(druks_db, [Summarize.kind])] == [asks.id]


async def test_a_link_answers_only_after_it_says_that_the_app_changed(
    tmp_path, druks_db, resume_spy, changed_app
):
    _, notification = await _parked_notification(druks_db)
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))
    url = f"/_external/notifications/{notification.correlation_token}/respond"

    refused = client.post(url, json={"control": "approve"})

    assert (refused.status_code, refused.json()["detail"]) == (
        403,
        "The app changed since this question. Read it again, then answer.",
    )
    assert resume_spy == []
    assert client.post(url, json={"control": "approve"}).status_code == 204


async def test_respond_closes_the_round_that_took_an_answer_from_another_place(
    druks_db, monkeypatch
):
    monkeypatch.setattr(Run, "resume", AsyncMock(return_value=False))
    _, notification = await _parked_notification(druks_db)

    with pytest.raises(StaleRoundError):
        await respond_to_notification(
            druks_db,
            notification.correlation_token,
            {"control": "approve", "answers": {"q1": "a"}, "note": ""},
        )


async def test_a_click_on_reject_repeats_no_text_that_the_person_changed(druks_db, resume_spy):
    ask = {
        **_IN_APP_ASK,
        "approves": "approval",
        "controls": [
            {"id": "continue", "note_required": False},
            {"id": "stop", "note_required": False},
        ],
        "questions": [],
        "reply_fields": ["action", "answers", "edits"],
        "editable_texts": [
            {"name": "message", "label": "Reply", "type": "text", "max_length": 2000, "value": "A"}
        ],
    }
    run, notification = await _account_notification(druks_db, ask=ask)

    _, outcome = await take_choice(
        druks_db,
        notification.correlation_token,
        "stop",
        user="U1",
        account_id=run.account_id,
        values={"edit:message": "B"},
        person="Ana",
        escape=str,
    )

    assert outcome == "Ana chose Reject."


async def test_only_the_chat_s_person_answers_in_its_thread(druks_db, resume_spy):
    _, notification = await _thread_notification(druks_db, ask={**_IN_APP_ASK, "questions": []})

    with pytest.raises(AnswerNotAllowedError):
        await _click(druks_db, notification, "approve", user="U2")

    assert resume_spy == []
    assert not notification.is_acknowledged


async def test_a_click_that_answers_in_a_thread_tells_the_chat(druks_db, resume_spy):
    run, notification = await _thread_notification(druks_db, ask={**_IN_APP_ASK, "questions": []})

    await _click(druks_db, notification, "approve")

    assert resume_spy == [
        {
            "id": run.id,
            "action": "approve",
            "answers": {},
            "note": "",
            "answered_by": "op@example.com",
        }
    ]
    internal = await druks_db.scalars(
        select(Message.body).where(
            Message.conversation_id == run.conversation_id, Message.is_internal
        )
    )
    answer = '{"action":"approve","answers":{},"note":"","answered_by":"op@example.com"}'
    assert list(internal) == [CLICK_ANSWER_MESSAGE.format(run=run.id, answer=answer)]


async def test_a_click_with_inputs_in_a_thread_answers_the_run_without_the_agent(
    druks_db, resume_spy, started
):
    run, notification = await _thread_notification(
        druks_db, ask={**_IN_APP_ASK, "questions": QUESTIONS}
    )

    await _click(
        druks_db,
        notification,
        "request_changes",
        values={
            "question:note": "mysql",
            "question:question:note": "",
            "note": " Use a queue. ",
            "question:why": " Because. ",
        },
    )

    assert resume_spy == [
        {
            "id": run.id,
            "action": "request_changes",
            "answers": {"note": "mysql", "why": "Because."},
            "note": "Use a queue.",
            "answered_by": "op@example.com",
        }
    ]
    assert notification.is_acknowledged
    answer = (
        '{"action":"request_changes","answers":{"note":"mysql","why":"Because."},'
        '"note":"Use a queue.","answered_by":"op@example.com"}'
    )
    click = CLICK_ANSWER_MESSAGE.format(run=run.id, answer=answer)
    assert await _list_messages(druks_db, notification) == [(click, True, "pending")]
    started.assert_not_awaited()


async def test_a_person_off_the_team_reads_that_before_the_missing_note(druks_db, resume_spy):
    _, notification = await _account_notification(druks_db, ask=_IN_APP_ASK)
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])

    with pytest.raises(AnswerNotAllowedError):
        await _click(druks_db, notification, "request_changes", values={"note": ""})

    assert resume_spy == []


async def test_a_control_that_needs_a_note_takes_an_answer_when_the_review_takes_no_note(
    druks_db, resume_spy
):
    run, notification = await _account_notification(
        druks_db, ask={**_IN_APP_ASK, "reply_fields": ["action", "answers"]}
    )

    await _click(druks_db, notification, "request_changes", values={"question:q1": "a"})

    assert resume_spy == [
        {
            "id": run.id,
            "action": "request_changes",
            "answers": {"q1": "a"},
            "note": "",
            "answered_by": "",
        }
    ]


@pytest.mark.parametrize(
    ("ask", "control", "label", "has_inputs"),
    [
        ({**_IN_APP_ASK, "questions": []}, "request_changes", "Request changes", False),
        (_IN_APP_ASK, "approve", "Approve", False),
        # The notification holds no inputs, because the review takes no answers and no note.
        ({**_IN_APP_ASK, "reply_fields": ["action"]}, "request_changes", "Request changes", True),
    ],
    ids=["channel-note", "channel-questions", "notification"],
)
async def test_a_click_that_needs_more_goes_to_the_chat_when_its_message_shows_no_inputs(
    druks_db, resume_spy, started, monkeypatch, ask, control, label, has_inputs
):
    monkeypatch.setattr(SlackChannel, "has_inputs", has_inputs)
    run, notification = await _thread_notification(druks_db, ask=ask)
    await request_approval(druks_db, run)

    await _click(druks_db, notification, control)

    assert resume_spy == []
    assert notification.is_acknowledged
    conversation = await druks_db.get(Conversation, run.conversation_id)
    click = await conversation.get_unanswered_message(druks_db)
    assert (click.body, click.role, click.is_internal) == (label, MessageRole.USER, False)
    started.assert_awaited_once_with(deliver, run.conversation_id)


CHOICES = {"actions": [{"id": "1", "label": "Postgres"}, {"id": "2", "label": "MySQL"}]}
FORM = {"fields": parse_fields(FORM_TEXT)}
ANSWERS = {
    "title": " Fix the build ",
    "notes": "",
    "budget": "15",
    "where": "production",
    "tags": ["shelf", "rack"],
    "size": "l",
    "notify": False,
}


async def _question_notification(druks_db, *, person="U1", ask=CHOICES):
    """An open question that the agent of a Slack chat with ``person`` asked at the end of
    its turn. The question has choices, or the fields of a form."""
    account = await Account.get_or_create(druks_db, "op@example.com")
    conversation = Conversation(
        account_id=account.id,
        source=ConversationSource.SLACK,
        user_id=person,
        thread_id="C9:1700000000.000100",
    )
    druks_db.add(conversation)
    await druks_db.flush()
    return await Notification.create(
        druks_db,
        conversation_id=conversation.id,
        reason="question.asked",
        body="Which database?",
        question_offset=0,
        **ask,
    )


async def _list_messages(druks_db, question) -> list:
    """The messages of the question's chat: body, whether Druks wrote it, and state."""
    messages = await druks_db.execute(
        select(Message.body, Message.is_internal, Message.state).where(
            Message.conversation_id == question.conversation_id
        )
    )
    return messages.all()


@pytest.fixture
def started(monkeypatch):
    """The chat deliveries that a click starts."""
    started = AsyncMock()
    monkeypatch.setattr(
        "druks.notifications.clicks.DBOS", SimpleNamespace(start_workflow_async=started)
    )
    return started


async def test_a_click_on_a_chat_question_is_the_person_s_next_message(druks_db, started):
    question = await _question_notification(druks_db)

    await _click(druks_db, question, "2")

    assert question.is_acknowledged
    assert await _list_messages(druks_db, question) == [("MySQL", False, "pending")]
    started.assert_awaited_once_with(deliver, question.conversation_id)


async def test_a_link_answers_no_chat_question(druks_db, started):
    # A link names nobody. It answers no chat, even one whose person is unknown.
    question = await _question_notification(druks_db, person=None)

    with pytest.raises(AnswerNotAllowedError):
        await respond_to_notification(druks_db, question.correlation_token, {"control": "1"})

    assert not question.is_acknowledged
    started.assert_not_awaited()


async def test_a_chat_without_a_run_takes_only_a_choice_that_its_question_offered(
    druks_db, started
):
    question = await _question_notification(druks_db)
    notice = await Notification.create(
        druks_db, conversation_id=question.conversation_id, reason="r", body="No buttons."
    )

    with pytest.raises(InvalidChoiceError, match="This question offers no choice '9'"):
        await _click(druks_db, question, "9")
    with pytest.raises(InvalidChoiceError):
        await _click(druks_db, notice, "1")

    assert not question.is_acknowledged
    started.assert_not_awaited()


async def _submit(druks_db, question, values, *, person="U1"):
    """The Submit of the form ``question`` by ``person``, with ``values`` in its inputs."""
    return await _click(druks_db, question, "submit", user=person, values=values)


@pytest.mark.parametrize(
    ("values", "body"),
    [
        (
            ANSWERS,
            "Title: Fix the build\nNotes: (no answer)\nBudget: 15\nWhere: Production\n"
            "Tags: Rack, Shelf\nSize: Large\nNotify the owner: No",
        ),
        (
            {"title": "Fix it", "size": "s", "notify": True},
            "Title: Fix it\nNotes: (no answer)\nBudget: (no answer)\nWhere: (no answer)\n"
            "Tags: (no answer)\nSize: Small\nNotify the owner: Yes",
        ),
    ],
    ids=["every-field", "the-required-fields"],
)
async def test_a_submit_by_the_person_is_their_next_message_with_a_line_for_each_field(
    druks_db, started, values, body
):
    question = await _question_notification(druks_db, ask=FORM)

    _, words = await _submit(druks_db, question, values)

    assert words == f"Ana answered:\n{body}"
    assert question.is_acknowledged
    assert await _list_messages(druks_db, question) == [(body, False, "pending")]
    started.assert_awaited_once_with(deliver, question.conversation_id)


BUDGET_REFUSAL = 'Write a number in "Budget". The minimum is 0. The maximum is 100. The step is 5.'


@pytest.mark.parametrize(
    ("fields", "values", "reason"),
    [
        (FORM_TEXT, {**ANSWERS, "title": "  "}, 'Answer "Title".'),
        (FORM_TEXT, {**ANSWERS, "size": ""}, 'Answer "Size".'),
        (FORM_TEXT, {**ANSWERS, "budget": "a lot"}, BUDGET_REFUSAL),
        (FORM_TEXT, {**ANSWERS, "budget": "nan"}, BUDGET_REFUSAL),
        (FORM_TEXT, {**ANSWERS, "budget": "105"}, BUDGET_REFUSAL),
        (FORM_TEXT, {**ANSWERS, "budget": "12"}, BUDGET_REFUSAL),
        (FORM_TEXT, {**ANSWERS, "where": "moon"}, 'Choose "Where" from its options.'),
        (FORM_TEXT, {**ANSWERS, "tags": ["shelf", "moon"]}, 'Choose "Tags" from its options.'),
        (
            '[CheckboxField(name="terms", label="I agree", is_required=True)]',
            {"terms": False},
            'Check "I agree".',
        ),
    ],
    ids=[
        "blank-text",
        "no-choice",
        "not-a-number",
        "not-a-finite-number",
        "above-the-maximum",
        "off-the-step",
        "unknown-option",
        "unknown-options",
        "unchecked-box",
    ],
)
async def test_a_submit_that_its_fields_refuse_leaves_the_form_open(
    druks_db, started, fields, values, reason
):
    question = await _question_notification(druks_db, ask={"fields": parse_fields(fields)})

    with pytest.raises(InvalidChoiceError) as refused:
        await _submit(druks_db, question, values)

    assert str(refused.value) == reason
    assert not question.is_acknowledged
    assert await _list_messages(druks_db, question) == []
    started.assert_not_awaited()


async def test_a_person_corrects_a_refused_submit_and_submits_again(druks_db, started):
    question = await _question_notification(druks_db, ask=FORM)

    with pytest.raises(InvalidChoiceError):
        await _submit(druks_db, question, {**ANSWERS, "budget": "a lot"})
    await _submit(druks_db, question, ANSWERS)

    assert question.is_acknowledged
    assert len(await _list_messages(druks_db, question)) == 1
    started.assert_awaited_once_with(deliver, question.conversation_id)


async def test_a_submit_by_another_person_answers_nothing(druks_db, started):
    question = await _question_notification(druks_db, ask=FORM)

    with pytest.raises(AnswerNotAllowedError):
        await _submit(druks_db, question, ANSWERS, person="U2")

    assert not question.is_acknowledged
    assert await _list_messages(druks_db, question) == []
    started.assert_not_awaited()


@pytest.mark.parametrize("is_seen", [True, False], ids=["closed-before", "claimed-meanwhile"])
async def test_a_submit_after_another_answer_creates_no_message(druks_db, started, is_seen):
    question = await _question_notification(druks_db, ask=FORM)
    # Another answer closed the form, before this Submit read it or while it checked it.
    await druks_db.execute(
        update(Notification)
        .where(Notification.id == question.id)
        .values(state=NotificationState.ACKNOWLEDGED.value),
        execution_options={"synchronize_session": "evaluate" if is_seen else False},
    )

    with pytest.raises(AlreadyAcknowledgedError):
        await _submit(druks_db, question, ANSWERS)

    assert await _list_messages(druks_db, question) == []
    started.assert_not_awaited()


async def test_the_respond_route_answers_no_form(tmp_path, druks_db, started):
    question = await _question_notification(druks_db, ask=FORM)
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{question.correlation_token}/respond",
        json={"control": "submit", "answers": {"title": "Fix the build"}},
    )

    assert response.status_code == 403
    assert (await druks_db.get(Notification, question.id, populate_existing=True)).state == (
        "pending"
    )
    assert await _list_messages(druks_db, question) == []
    started.assert_not_awaited()


async def test_respond_route_codes_and_secret_hygiene(tmp_path, druks_db, resume_spy):
    _, notification = await _parked_notification(druks_db)
    token = notification.correlation_token
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    unknown = client.post(
        "/_external/notifications/no-such-token/respond", json={"control": "approve"}
    )
    assert unknown.status_code == 404
    assert "no-such-token" not in unknown.json()["detail"]

    bad_control = client.post(
        f"/_external/notifications/{token}/respond", json={"control": "merge"}
    )
    assert bad_control.status_code == 422

    bad_question = client.post(
        f"/_external/notifications/{token}/respond",
        json={"control": "approve", "answers": {"q9": "x"}},
    )
    assert bad_question.status_code == 422

    blank_answer = client.post(
        f"/_external/notifications/{token}/respond",
        json={"control": "approve", "answers": {"q1": "   "}},
    )
    assert blank_answer.status_code == 422

    empty_changes = client.post(
        f"/_external/notifications/{token}/respond", json={"control": "request_changes"}
    )
    assert empty_changes.status_code == 422
    assert resume_spy == []

    ok = client.post(f"/_external/notifications/{token}/respond", json={"control": "approve"})
    assert ok.status_code == 204
    assert len(resume_spy) == 1

    again = client.post(f"/_external/notifications/{token}/respond", json={"control": "approve"})
    assert again.status_code == 409
    assert len(resume_spy) == 1
    for response in (unknown, bad_control, bad_question, blank_answer, empty_changes, again):
        assert token not in response.text


async def test_the_respond_route_takes_answers_without_a_note(tmp_path, druks_db, resume_spy):
    run, notification = await _account_notification(druks_db, ask=_IN_APP_ASK)
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "request_changes", "answers": {"q1": "a"}},
    )

    assert response.status_code == 204
    assert resume_spy == [
        {
            "id": run.id,
            "action": "request_changes",
            "answers": {"q1": "a"},
            "note": "",
            "answered_by": "",
        }
    ]


async def test_respond_external_notification_not_answerable(tmp_path, druks_db, resume_spy):
    _, notification = await _parked_notification(
        druks_db, ask={"presentation": "external", "label": "Answer on the ticket"}
    )
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert response.status_code == 422
    assert "informational" in response.json()["detail"]
    assert resume_spy == []


async def test_respond_runless_notification_not_answerable(tmp_path, druks_db, resume_spy):
    account = await Account.get_or_create(druks_db, "op@example.com")
    notification = await Notification.create(
        druks_db, account_id=account.id, reason="r", body="b", subject=_SUBJECT
    )
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert response.status_code == 422
    assert resume_spy == []


async def test_respond_stale_round_409(tmp_path, druks_db, resume_spy):
    run = Run(
        account_id=(await Account.get_or_create(druks_db, "op@example.com")).id,
        id=str(uuid7()),
        kind=Summarize.kind,
        input_gate="review",
        input_request=_IN_APP_ASK,
        input_requested_at=Base.utc_now(),
    )
    druks_db.add(run)
    await druks_db.flush()
    await seed_dbos_status(druks_db, run.id, "parked")
    notification = await Notification.create(
        druks_db,
        account_id=run.account_id,
        reason="gate.parked",
        body="review",
        subject=_SUBJECT,
        run_id=run.id,
        run_parked_at=run.input_requested_at - timedelta(minutes=1),
    )
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert response.status_code == 409
    assert resume_spy == []


async def test_respond_run_no_longer_parked_409(tmp_path, druks_db, resume_spy):
    _, notification = await _parked_notification(druks_db, run_state="finished")
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert response.status_code == 409
    assert resume_spy == []


async def test_respond_direct_call_rejects_whitespace_only_content(druks_db, resume_spy):
    # The core is also the boundary of a direct call. The HTTP models remove the whitespace
    # around a value. The Slack path does not use them. Blank means blank on every path.
    _, notification = await _parked_notification(druks_db)

    with pytest.raises(InvalidChoiceError):
        await respond_to_notification(
            druks_db,
            notification.correlation_token,
            {"control": "approve", "answers": {"q1": "   "}},
        )
    with pytest.raises(InvalidChoiceError):
        await respond_to_notification(
            druks_db,
            notification.correlation_token,
            {"control": "request_changes", "note": "   "},
        )
    assert resume_spy == []
    assert (await druks_db.get(Notification, notification.id)).state == "pending"


async def test_respond_ask_without_presentation_not_answerable(tmp_path, druks_db, resume_spy):
    # An ask that does not declare in_app takes no answer through this path. The answer is
    # the mapped 422, not a crash.
    _, notification = await _parked_notification(
        druks_db, ask={"label": "legacy ask", "controls": ["approve"]}
    )
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert response.status_code == 422
    assert resume_spy == []


async def test_a_link_answers_only_a_run_of_an_app_that_no_team_lists(
    tmp_path, druks_db, resume_spy
):
    open_run, open_notification = await _parked_notification(druks_db)
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))
    opened = client.post(
        f"/_external/notifications/{open_notification.correlation_token}/respond",
        json={"control": "approve"},
    )
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    _, listed_notification = await _parked_notification(druks_db)
    refused = client.post(
        f"/_external/notifications/{listed_notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert opened.status_code == 204
    assert refused.status_code == 403
    assert [call["id"] for call in resume_spy] == [open_run.id]
    assert not (await druks_db.get(Notification, listed_notification.id)).is_acknowledged


async def test_a_run_of_an_app_that_is_not_installed_takes_no_answer(
    tmp_path, druks_db, resume_spy
):
    run, notification = await _parked_notification(druks_db)
    run.kind = "removed_app.work"
    await druks_db.flush()
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    response = client.post(
        f"/_external/notifications/{notification.correlation_token}/respond",
        json={"control": "approve"},
    )

    assert response.status_code == 404
    assert resume_spy == []
