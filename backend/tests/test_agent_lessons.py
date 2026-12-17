import pytest
from druks.accounts.models import Account
from druks.agents.constants import LESSONS_CAP
from druks.agents.enums import LessonState
from druks.agents.models import Agent, Lesson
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


async def _add_lesson(druks_db, agent, owner, text, *, replaces=(), state=LessonState.PROPOSED):
    lesson = Lesson(
        agent_id=agent.id,
        text=text,
        state=state,
        replaces=list(replaces),
        corrected_by=owner.id,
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

    with pytest.raises(ValidationError, match="no longer accepted"):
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

    await merge.roll_back(druks_db)

    assert merge.state == LessonState.RETIRED
    assert await agent.list_lessons(druks_db) == [tags, notes]


async def test_a_chain_of_replacements_rolls_back_one_step_at_a_time(druks_db, agent, owner):
    first = await _add_lesson(druks_db, agent, owner, "Tag it.", state=LessonState.ACCEPTED)
    second = await _add_lesson(druks_db, agent, owner, "Tag it as vX.Y.", replaces=[first.id])
    await second.accept(druks_db, decided_by=owner)
    third = await _add_lesson(druks_db, agent, owner, "Tag it as vX.Y.Z.", replaces=[second.id])
    await third.accept(druks_db, decided_by=owner)

    with pytest.raises(ValidationError, match="The lesson is retired"):
        await second.roll_back(druks_db)
    await third.roll_back(druks_db)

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

    await merge.roll_back(druks_db)

    assert await druks_db.scalar(select(Lesson.state).where(Lesson.id == tags.id)) == "accepted"
