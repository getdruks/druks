from datetime import datetime

from pydantic import ConfigDict, Field

from druks import ui
from druks.notifications.datastructures import LoginNoticeReason
from druks.schemas import Schema


class InboxWorkflowQuestion(Schema):
    run: str
    app: str | None
    asked_at: datetime
    unread_notification: str | None
    conversation_id: str | None
    title: str
    question: str
    subject_app: str | None
    subject_type: str | None
    subject_id: str | None
    subject_label: str | None
    parents: list[ui.Link]


class InboxChatQuestion(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation: str
    asked_at: datetime
    title: str


class InboxLesson(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    agent_name: str
    text: str
    corrected_by: str
    asked_at: datetime
    is_flagged: bool
    replaces: list[str]


class InboxNotice(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    asked_at: datetime
    unread_notification: str | None
    reason: LoginNoticeReason
    body: str
    login_label: str
    login_expires_at: datetime | None
    profile_id: str | None


NeedsYouItem = InboxWorkflowQuestion | InboxChatQuestion | InboxLesson | InboxNotice


class ResolvedNotice(InboxNotice):
    # A notice that is resolved has no mark, and its login has a new end.
    unread_notification: None = None
    login_expires_at: None = None
    done_at: datetime
    username: str


class InboxAnswer(Schema):
    id: str
    run: str
    app: str | None
    title: str
    subject_app: str | None
    subject_type: str | None
    subject_id: str | None
    subject_label: str | None
    parents: list[ui.Link]
    asked_at: datetime
    question: str | None
    context: str | None
    questions: list[dict]
    editable_texts: list[dict]
    artifact_id: str | None
    artifact_title: str | None
    is_approval: bool
    done_at: datetime
    username: str | None
    action: str | None
    note: str | None
    answers: dict[str, str]
    changed_fields: dict[str, str]


class InboxDonePage(Schema):
    items: list[InboxAnswer | ResolvedNotice]
    has_more: bool


class WorkflowUpdate(Schema):
    run: str
    workflow: str | None
    started_at: datetime
    started_by: str | None
    app: str | None
    title: str
    subject_app: str | None
    subject_type: str | None
    subject_id: str | None
    subject_label: str | None
    parents: list[ui.Link]
    at: datetime
    unread_notification: str | None
    reconnect: dict[str, str] | None
    can_retry: bool
    # Only a failure has the reason.
    failure: str | None = None
    # Only a wait has the phase, waiting_for_quota or waiting_for_credit, and the provider.
    # Only a wait for a quota has the time.
    phase: str | None = None
    provider: str | None = None
    resumes_at: datetime | None = None
    # The task in words that the run does, and the item that the task is for.
    task: str | None = None
    item: str | None = None


class FileUpdate(Schema):
    model_config = ConfigDict(from_attributes=True)

    file: str = Field(validation_alias="file_name")
    # The kind that the file gives. A file that is not valid can give none, and Druks reads
    # none of a file that it refused with the manifests folder.
    kind: str | None = Field(validation_alias="type_name")
    title: str
    at: datetime = Field(validation_alias="changed_at")
    # A watcher with no problem is in the list because nothing takes its event.
    problems: list[str]


class SkillUpdate(Schema):
    model_config = ConfigDict(from_attributes=True)

    collection: str
    title: str
    at: datetime
    sync_failure: str


class FinishedUpdate(Schema):
    """A workflow that finished for a web chat. ``id`` is the notice of its person. The
    item leaves when the person opens the chat."""

    id: str
    conversation: str
    title: str
    at: datetime


InboxUpdate = WorkflowUpdate | FileUpdate | SkillUpdate | FinishedUpdate


class WaitingCounts(Schema):
    total: int
    by_app: dict[str, int]
    by_page: dict[str, int]
