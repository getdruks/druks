"""The accounts, the sign-ins and the files that an app of the app server reads. Core sends those
that a request names, and the app server keeps a copy of each in the table of the same name."""

from collections.abc import Collection, Sequence

from sqlalchemy import column, or_, select, table
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.apps import App
from druks.durable.engine import step_session
from druks.files.models import FileRecord
from druks.models import Base
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services import Connection
from druks.user_settings.models import SettingsOverride
from druks.workflows import Workflow

from . import schemas


async def read_copies(
    session: AsyncSession,
    *,
    account_ids: Collection[str | None] = (),
    usernames: Collection[str] = (),
    sign_in_ids: Collection[str] = (),
    file_ids: Collection[str] = (),
    app: type[App] | None = None,
) -> dict:
    """The ``Copies`` of the rows of core with these ids, and of the accounts with these
    ``usernames``. A sign-in brings the account that owns it. An ``app`` with a field of the
    type ``agent`` brings the public agents."""
    sign_in_rows = []
    if sign_in_ids:
        statement = select(VaultSecret).where(
            VaultSecret.id.in_(sign_in_ids), VaultSecret.kind == SecretKind.OAUTH
        )
        sign_in_rows = (await session.scalars(statement)).all()
    all_account_ids = {*account_ids, *(row.account_id for row in sign_in_rows)} - {None}
    account_rows = []
    if all_account_ids or usernames:
        statement = select(Account).where(
            or_(Account.id.in_(all_account_ids), Account.username.in_(usernames))
        )
        account_rows = (await session.scalars(statement)).all()
    file_rows = []
    if file_ids:
        file_rows = (
            await session.scalars(select(FileRecord).where(FileRecord.id.in_(file_ids)))
        ).all()
    agents = []
    if app and "agent" in app._form_types:
        agents = await Agent.list_public(session)
    copies = schemas.Copies(
        accounts=account_rows, sign_ins=sign_in_rows, files=file_rows, agents=agents
    )
    return copies.model_dump(mode="json")


async def read_current_fields(run: Workflow, request: dict) -> dict:
    """The fields of ``request``, a ``StepRequest`` of ``run``, that core reads again at each
    try."""
    async with step_session() as session:
        return {
            "copies": await read_run_copies(session, run, request),
            "overrides": await SettingsOverride.get_app_overrides(session, run.app),
        }


async def read_run_copies(session: AsyncSession, run: Workflow, request: dict) -> dict:
    """The ``Copies`` for ``request``, a ``StepRequest`` of ``run``: its account, the sign-in that
    it is about, what its input and the last answer of core name, and the agents that its app
    can save. An earlier call of the run brought what each answer before that names."""
    names = find_rows_to_copy(run._checked_inputs, request["input"])
    subject = request["subject"]
    if subject and subject["type"] == Connection.subject_type:
        # The id of an item of the sign-in starts with the id of the sign-in.
        names["sign_in_ids"].append(subject["id"].partition("/")[0])
    match request["history"][-1:]:
        case [{"op": "instruction" | "run", "result": {"files": files}}]:
            names["file_ids"] += [file["id"] for file in files.values()]
        # The answer of a service. Core stored a file that it gave, and the id names it.
        case [{"op": "call", "result": {"id": str(id)}}]:
            names["file_ids"].append(id)
        case [{"op": "sign_ins", "result": {"username": username, "sign_ins": sign_ins}}]:
            names["usernames"].append(username)
            names["sign_in_ids"] += sign_ins.values()
        case [{"op": "values", "result": checked}]:
            for entry in checked:
                if not entry["refusal"]:
                    argument = "usernames" if entry["type"] == "user" else "file_ids"
                    names[argument].append(entry["value"])
    app = registry.get_app(run.app) if run.app else None
    return await read_copies(session, account_ids=[run.account_id], app=app, **names)


def find_rows_to_copy(input_types: dict[str, str], values: dict) -> dict[str, list[str]]:
    """The users, the sign-ins and the files that ``values`` name, as ``read_copies`` takes
    them. ``input_types`` holds the type of each value: a user, a file, a repository or a
    service."""
    names = {"usernames": [], "sign_in_ids": [], "file_ids": []}
    for name, type_ in input_types.items():
        value = values.get(name)
        if value and type_ != "repository":
            names[{"user": "usernames", "file": "file_ids"}.get(type_, "sign_in_ids")].append(value)
    return names


async def save_copies(copies: schemas.Copies) -> None:
    """Save what core sent, in a transaction of its own. Each request takes the rows in one
    order, so two of them never block each other for good."""
    async with step_session() as session:
        await add_or_update_copies(session, copies)
        if deleted := copies.deleted_files:
            statement = (
                select(FileRecord)
                .where(FileRecord.id.in_(deleted), FileRecord.deleted_at.is_(None))
                .order_by(FileRecord.id)
                .with_for_update(key_share=True)
            )
            for record in await session.scalars(statement):
                record.deleted_at = deleted[record.id]


async def add_or_update_copies(session: AsyncSession, copies: schemas.Copies) -> None:
    await _add_or_update_rows(session, Account, copies.accounts)
    await _add_or_update_rows(session, VaultSecret, copies.sign_ins)
    await _add_or_update_rows(session, FileRecord, copies.files)


async def _add_or_update_rows(
    session: AsyncSession,
    model: type[Base],
    rows: Sequence[schemas.AccountCopy | schemas.SignInCopy | schemas.FileCopy],
) -> None:
    """Add each of ``rows`` to the table of ``model``, or change the copy that differs."""
    if not rows:
        return
    names = list(type(rows[0]).model_fields)
    # An insert into the table of the model gives each other column its default, and a column
    # that core did not send stays null.
    copied = table(
        model.__tablename__, *(column(name, model.__table__.c[name].type) for name in names)
    )
    statement = insert(copied).values(
        [row.model_dump() for row in sorted(rows, key=lambda row: row.id)]
    )
    names.remove("id")
    sent = statement.excluded
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["id"],
            set_={name: sent[name] for name in names},
            where=or_(*(copied.c[name].is_distinct_from(sent[name]) for name in names)),
        )
    )
