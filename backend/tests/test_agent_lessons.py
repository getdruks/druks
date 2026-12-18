from pathlib import Path

import pytest
from conftest import IDENTITY_HEADER, header_client
from druks.accounts.models import Account
from druks.agents.constants import LESSONS_CAP
from druks.agents.enums import LessonState
from druks.agents.models import Agent, Lesson
from druks.chat.models import Conversation
from druks.exceptions import ValidationError
from sqlalchemy import select, update


@pytest.fixture
async def owner(druks_db):
    return await Account.get_or_create(druks_db, "owner@example.com")


@pytest.fixture
async def agent(druks_db, owner):
    agent = Agent(
        name="Release manager",
        slug="release-manager",
        description="Releases apps.",
        instructions="Open the release pull request.",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    return agent


async def _add_lesson(
    druks_db,
    agent,
    owner,
    text,
    *,
    replaces=(),
    state=LessonState.PROPOSED,
    conversation_id=None,
):
    lesson = Lesson(
        agent_id=agent.id,
        text=text,
        state=state,
        replaces=list(replaces),
        corrected_by=owner.id,
        conversation_id=conversation_id,
    )
    druks_db.add(lesson)
    await druks_db.flush()
    return lesson


async def test_accepting_a_lesson_that_replaces_others_retires_them(druks_db, agent, owner):
    tags = await _add_lesson(druks_db, agent, owner, "Tag the release.", state=LessonState.ACCEPTED)
    notes = await _add_lesson(druks_db, agent, owner, "Write notes.", state=LessonState.ACCEPTED)
    merge = await _add_lesson(
        druks_db, agent, owner, "Tag the release and write its notes.", replaces=[tags.id, notes.id]
    )

    await merge.accept(druks_db, decided_by=owner)

    assert (tags.state, notes.state) == (LessonState.RETIRED, LessonState.RETIRED)
    assert (merge.state, merge.decided_by) == (LessonState.ACCEPTED, owner.id)
    assert merge.decided_at
    assert await agent.list_lessons(druks_db) == [merge]


async def test_a_lesson_cannot_replace_one_that_is_no_longer_accepted(druks_db, agent, owner):
    tags = await _add_lesson(druks_db, agent, owner, "Tag the release.", state=LessonState.ACCEPTED)
    first = await _add_lesson(druks_db, agent, owner, "Tag it as vX.Y.Z.", replaces=[tags.id])
    second = await _add_lesson(druks_db, agent, owner, "Tag it after CI.", replaces=[tags.id])
    await first.accept(druks_db, decided_by=owner)

    with pytest.raises(ValidationError, match="changed after it was proposed"):
        await second.accept(druks_db, decided_by=owner)

    assert second.state == LessonState.PROPOSED


async def test_accepting_past_the_cap_fails_and_changes_nothing(druks_db, agent, owner):
    await _add_lesson(druks_db, agent, owner, "a" * (LESSONS_CAP - 10), state=LessonState.ACCEPTED)
    lesson = await _add_lesson(druks_db, agent, owner, "Write the notes in English.")

    with pytest.raises(ValidationError, match="over the cap of 2000"):
        await lesson.accept(druks_db, decided_by=owner)

    assert lesson.state == LessonState.PROPOSED


async def test_rolling_back_a_merge_restores_what_it_replaced_and_retires_it(
    druks_db, agent, owner
):
    tags = await _add_lesson(druks_db, agent, owner, "Tag the release.", state=LessonState.ACCEPTED)
    notes = await _add_lesson(druks_db, agent, owner, "Write notes.", state=LessonState.ACCEPTED)
    merge = await _add_lesson(
        druks_db, agent, owner, "Tag the release and write its notes.", replaces=[tags.id, notes.id]
    )
    await merge.accept(druks_db, decided_by=owner)

    await merge.roll_back(druks_db, retired_by=owner)

    assert merge.state == LessonState.RETIRED
    assert await agent.list_lessons(druks_db) == [tags, notes]


async def test_a_chain_of_replacements_rolls_back_one_step_at_a_time(druks_db, agent, owner):
    first = await _add_lesson(druks_db, agent, owner, "Tag it.", state=LessonState.ACCEPTED)
    second = await _add_lesson(druks_db, agent, owner, "Tag it as vX.Y.", replaces=[first.id])
    await second.accept(druks_db, decided_by=owner)
    third = await _add_lesson(druks_db, agent, owner, "Tag it as vX.Y.Z.", replaces=[second.id])
    await third.accept(druks_db, decided_by=owner)

    with pytest.raises(ValidationError, match="The lesson is retired"):
        await second.roll_back(druks_db, retired_by=owner)
    await third.roll_back(druks_db, retired_by=owner)

    assert await agent.list_lessons(druks_db) == [second]


async def test_a_rollback_restores_a_lesson_that_the_session_holds_out_of_date(
    druks_db, agent, owner
):
    tags = await _add_lesson(druks_db, agent, owner, "Tag the release.", state=LessonState.ACCEPTED)
    merge = await _add_lesson(druks_db, agent, owner, "Tag it as vX.Y.Z.", replaces=[tags.id])
    # Another transaction accepts the merge while this session still holds the lesson as
    # accepted.
    for lesson_id, state in ((tags.id, LessonState.RETIRED), (merge.id, LessonState.ACCEPTED)):
        await druks_db.execute(
            update(Lesson)
            .where(Lesson.id == lesson_id)
            .values(state=state)
            .execution_options(synchronize_session=False)
        )

    await merge.roll_back(druks_db, retired_by=owner)

    assert await druks_db.scalar(select(Lesson.state).where(Lesson.id == tags.id)) == "accepted"


async def _read(druks_db, lesson):
    return await druks_db.scalar(
        select(Lesson).where(Lesson.id == lesson.id).execution_options(populate_existing=True)
    )


async def test_the_owner_decides_each_lesson_and_each_action_records_who(
    tmp_path: Path, druks_db, agent, owner
):
    owner.role = "member"
    member = await Account.get_or_create(druks_db, "member@example.com")
    conversation = await Conversation.create(
        druks_db, account_id=member.id, body="Write notes.", agent_id=agent.id
    )
    proposal = await _add_lesson(druks_db, agent, owner, "Tag the release.")
    unwanted = await _add_lesson(druks_db, agent, owner, "Skip the notes.")
    notes = await _add_lesson(
        druks_db,
        agent,
        member,
        "Write notes.",
        state=LessonState.ACCEPTED,
        conversation_id=conversation.id,
    )
    notes.is_flagged = True
    stale = await _add_lesson(druks_db, agent, owner, "Use CI 1.", state=LessonState.ACCEPTED)
    await druks_db.flush()
    url = f"/api/agents/{agent.id}/lessons"
    headers = {IDENTITY_HEADER: owner.username}

    with header_client(tmp_path) as client:
        refused = [
            client.post(f"{url}/{notes.id}/edit", json={"text": "   "}, headers=headers),
            client.post(f"{url}/{notes.id}/edit", json={"text": notes.text}, headers=headers),
        ]
        answers = [
            client.post(f"{url}/{proposal.id}/accept", json={"text": "Tag it."}, headers=headers),
            client.post(f"{url}/{unwanted.id}/decline", headers=headers),
            client.post(
                f"{url}/{notes.id}/edit", json={"text": "Write short notes."}, headers=headers
            ),
            client.post(f"{url}/{stale.id}/retire", headers=headers),
        ]
        edited = await druks_db.scalar(select(Lesson).where(Lesson.text == "Write short notes."))
        answers.append(client.post(f"{url}/{edited.id}/roll-back", headers=headers))
        listed = client.get(url, headers=headers).json()

    assert [answer.status_code for answer in refused] == [422, 422]
    assert [answer.status_code for answer in answers] == [204] * 5
    proposal, unwanted, notes, stale, edited = [
        await _read(druks_db, lesson) for lesson in (proposal, unwanted, notes, stale, edited)
    ]
    assert (proposal.state, proposal.text, proposal.is_edited, proposal.decided_by) == (
        LessonState.ACCEPTED,
        "Tag it.",
        True,
        owner.id,
    )
    assert (unwanted.state, unwanted.decided_by) == (LessonState.DECLINED, owner.id)
    assert (edited.text, edited.replaces, edited.decided_by) == (
        "Write short notes.",
        [notes.id],
        owner.id,
    )
    assert (edited.conversation_id, edited.corrected_by, edited.is_flagged) == (
        conversation.id,
        member.id,
        True,
    )
    assert (edited.state, edited.retired_by) == (LessonState.RETIRED, owner.id)
    assert (stale.state, stale.retired_by) == (LessonState.RETIRED, owner.id)
    assert await agent.list_lessons(druks_db) == [proposal, notes]
    assert {lesson["id"]: lesson["state"] for lesson in listed} == {
        proposal.id: LessonState.ACCEPTED,
        unwanted.id: LessonState.DECLINED,
        notes.id: LessonState.ACCEPTED,
        stale.id: LessonState.RETIRED,
        edited.id: LessonState.RETIRED,
    }
    assert {lesson["retiredBy"]["id"] for lesson in listed if lesson["retiredBy"]} == {owner.id}


async def test_another_user_reads_the_accepted_lessons_of_a_public_agent_and_changes_none(
    tmp_path: Path, druks_db, agent, owner
):
    owner.role = "member"
    other = await Account.get_or_create(druks_db, "other@example.com")
    accepted = await _add_lesson(druks_db, agent, owner, "Tag it.", state=LessonState.ACCEPTED)
    proposal = await _add_lesson(druks_db, agent, owner, "Write notes.")
    url = f"/api/agents/{agent.id}/lessons"
    headers = {IDENTITY_HEADER: other.username}

    with header_client(tmp_path) as client:
        listed = client.get(url, headers=headers)
        changes = [
            client.post(f"{url}/{proposal.id}/accept", headers=headers),
            client.post(f"{url}/{proposal.id}/decline", headers=headers),
            client.post(f"{url}/{accepted.id}/edit", json={"text": "Tag."}, headers=headers),
            client.post(f"{url}/{accepted.id}/retire", headers=headers),
            client.post(f"{url}/{accepted.id}/roll-back", headers=headers),
        ]
        agent.is_private = True
        await druks_db.flush()
        private = client.get(url, headers=headers)

    assert [lesson["id"] for lesson in listed.json()] == [accepted.id]
    assert [change.status_code for change in changes] == [403] * 5
    assert private.status_code == 404


async def test_a_lesson_links_its_conversation_only_for_who_can_open_it(
    tmp_path: Path, druks_db, agent, owner
):
    member = await Account.get_or_create(druks_db, "member@example.com")
    conversation = await Conversation.create(
        druks_db, account_id=member.id, body="Tag it.", agent_id=agent.id
    )
    await _add_lesson(
        druks_db,
        agent,
        member,
        "Tag the release.",
        state=LessonState.ACCEPTED,
        conversation_id=conversation.id,
    )
    url = f"/api/agents/{agent.id}/lessons"

    with header_client(tmp_path) as client:
        [seen_by_owner] = client.get(url, headers={IDENTITY_HEADER: owner.username}).json()
        [seen_by_member] = client.get(url, headers={IDENTITY_HEADER: member.username}).json()

    assert (seen_by_owner["conversationId"], seen_by_owner["correctedBy"]["id"]) == (
        None,
        member.id,
    )
    assert seen_by_member["conversationId"] == conversation.id
