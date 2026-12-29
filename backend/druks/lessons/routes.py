from typing import Annotated

from fastapi import APIRouter, Body, Depends
from sqlalchemy import select

from druks.accounts.dependencies import current_session_account
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.agents.routes import require_agent_editor
from druks.agents.schemas import NonBlank
from druks.api.dependencies import SessionDep
from druks.chat.models import Conversation
from druks.exceptions import ObjectNotFound
from druks.lessons.enums import LessonState
from druks.lessons.models import Lesson
from druks.lessons.schemas import LessonResponse

router = APIRouter(prefix="/api/agents", tags=["agents"])


@router.get(
    "/{agent_id}/lessons",
    response_model=list[LessonResponse],
    response_model_by_alias=True,
)
async def list_agent_lessons(
    agent_id: str, session: SessionDep, account: Account = Depends(current_session_account)
) -> list[dict]:
    """Everyone who can open the agent gets its accepted lessons. People who can change
    the agent also get the proposals and the declined, retired and moved lessons."""
    agent = await Agent.get_for_account(session, agent_id, account)
    states = [LessonState.ACCEPTED]
    can_edit = account.can_edit(agent)
    if can_edit:
        states += [
            LessonState.PROPOSED,
            LessonState.DECLINED,
            LessonState.RETIRED,
            LessonState.MOVED,
        ]
    lessons = await Lesson.list_for_agent(session, agent, states=states)
    people = {
        person.id: person
        for person in await session.scalars(
            select(Account).where(
                Account.id.in_(
                    {lesson.corrected_by for lesson in lessons}
                    | {lesson.decided_by for lesson in lessons}
                    | {lesson.retired_by for lesson in lessons}
                )
            )
        )
    }
    # A lesson from another person's conversation shows its rule, not the conversation.
    readable = set(
        await session.scalars(
            select(Conversation.id).where(
                Conversation.id.in_([lesson.conversation_id for lesson in lessons]),
                Conversation.is_active,
                Conversation.is_visible_to(account),
                Conversation.in_current_scope(),
            )
        )
    )
    return [
        {
            "id": lesson.id,
            "text": lesson.text,
            "state": lesson.state,
            "replaces": lesson.replaces,
            "conversation_id": lesson.conversation_id
            if lesson.conversation_id in readable
            else None,
            "corrected_by": people[lesson.corrected_by],
            "decided_by": people.get(lesson.decided_by),
            "decided_at": lesson.decided_at,
            "retired_by": people.get(lesson.retired_by),
            "retired_at": lesson.retired_at,
            "is_edited": lesson.is_edited,
            "is_flagged": lesson.is_flagged,
            "outside_read": lesson.outside_read
            if lesson.is_flagged and (can_edit or lesson.conversation_id in readable)
            else None,
        }
        for lesson in lessons
    ]


async def get_agent_lesson(agent_id: str, lesson_id: str, session: SessionDep) -> Lesson:
    lesson = await session.get(Lesson, lesson_id)
    if lesson and lesson.agent_id == agent_id:
        return lesson
    raise ObjectNotFound("lesson", {"id": lesson_id})


@router.post(
    "/{agent_id}/lessons/{lesson_id}/accept",
    status_code=204,
    dependencies=[Depends(require_agent_editor)],
)
async def accept_agent_lesson(
    session: SessionDep,
    text: Annotated[NonBlank | None, Body(embed=True)] = None,
    lesson: Lesson = Depends(get_agent_lesson),
    account: Account = Depends(current_session_account),
) -> None:
    await lesson.accept(session, decided_by=account, text=text)


@router.post(
    "/{agent_id}/lessons/{lesson_id}/decline",
    status_code=204,
    dependencies=[Depends(require_agent_editor)],
)
async def decline_agent_lesson(
    session: SessionDep,
    lesson: Lesson = Depends(get_agent_lesson),
    account: Account = Depends(current_session_account),
) -> None:
    await lesson.decline(session, decided_by=account)


@router.post(
    "/{agent_id}/lessons/{lesson_id}/edit",
    status_code=204,
    dependencies=[Depends(require_agent_editor)],
)
async def edit_agent_lesson(
    session: SessionDep,
    text: Annotated[NonBlank, Body(embed=True)],
    lesson: Lesson = Depends(get_agent_lesson),
    account: Account = Depends(current_session_account),
) -> None:
    await lesson.edit(session, text, decided_by=account)


@router.post(
    "/{agent_id}/lessons/{lesson_id}/retire",
    status_code=204,
    dependencies=[Depends(require_agent_editor)],
)
async def retire_agent_lesson(
    session: SessionDep,
    lesson: Lesson = Depends(get_agent_lesson),
    account: Account = Depends(current_session_account),
) -> None:
    await lesson.retire(session, retired_by=account)


@router.post(
    "/{agent_id}/lessons/{lesson_id}/roll-back",
    status_code=204,
    dependencies=[Depends(require_agent_editor)],
)
async def roll_back_agent_lesson(
    session: SessionDep,
    lesson: Lesson = Depends(get_agent_lesson),
    account: Account = Depends(current_session_account),
) -> None:
    await lesson.roll_back(session, retired_by=account)


@router.post(
    "/{agent_id}/lessons/{lesson_id}/move",
    status_code=204,
    dependencies=[Depends(require_agent_editor)],
)
async def move_agent_lesson(
    session: SessionDep,
    lesson: Lesson = Depends(get_agent_lesson),
    account: Account = Depends(current_session_account),
) -> None:
    await lesson.move(session, moved_by=account)
