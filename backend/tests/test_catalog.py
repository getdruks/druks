import shutil
from importlib.metadata import version
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from conftest import record_queries
from druks import registry, testing
from druks.api.server import app
from druks.apps import App, loader
from druks.apps.exceptions import SettingsDeclarationError
from druks.catalog import Catalog, reader, records, writer
from druks.catalog.exceptions import CatalogMissingError, NoReleaseError, SubjectOwnerError
from druks.catalog.files import FileSet
from druks.catalog.models import CatalogRecord, Installation, Release
from druks.durable.datastructures import Subject
from druks.manifests.definitions import Definitions
from druks.mcp.exceptions import InvalidAgentToolError
from druks.mcp.server import create_mcp_app, get_tools
from druks.models import StoredSubject
from druks.registry import get_app, get_workflow
from druks.settings import configure_settings, get_settings
from druks.workflows import Workflow
from druks_field_notes.models import Note
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, true
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

FOLDER = Path(__file__).parent
READ_PUSHES = """\
apiVersion: druks/v1
kind: Workflow
name: read-pushes
runs: {onEvent: {github.pr_opened: {}, github.repo_pushed: {}}}
steps: [{name: read, run: "true"}]
"""


@pytest.fixture
async def installation(druks_db, monkeypatch):
    """A database where nothing started yet, read as a server reads it."""
    monkeypatch.setattr(Catalog, "current", classmethod(testing._read_current_catalog))
    await druks_db.execute(text("TRUNCATE installation, releases CASCADE"))
    registry.set_definitions(Definitions.read(FileSet()))
    return druks_db


async def get_installation(session) -> tuple[str | None, str | None, int]:
    row = await session.scalar(select(Installation).execution_options(populate_existing=True))
    return row.current_release, row.previous_release, row.generation


async def test_the_first_start_makes_a_release_and_the_next_start_keeps_it(installation):
    await writer.install(installation, app)
    first, previous, generation = await get_installation(installation)
    await writer.install(installation, app)

    assert (previous, generation) == (None, 1)
    assert await get_installation(installation) == (first, None, 1)
    release = (await installation.scalars(select(Release))).one()
    assert (release.id, release.made_with) == (first, "boot")


async def test_a_start_with_the_definitions_of_a_tool_in_another_order_keeps_the_release(
    installation, monkeypatch
):
    await writer.install(installation, app)
    before = await get_installation(installation)
    tool = next(
        tool
        for tool in get_tools(app).by_name.values()
        if len(tool.parameters.get("$defs", ())) > 1
    )
    definitions = dict(reversed(tool.parameters["$defs"].items()))
    monkeypatch.setattr(tool, "parameters", {**tool.parameters, "$defs": definitions})

    await writer.install(installation, app)

    assert await get_installation(installation) == before


async def test_a_start_with_the_events_of_a_file_in_another_order_makes_a_release(
    installation, manifests, monkeypatch
):
    (manifests / "read-pushes.yaml").write_text(READ_PUSHES)
    loader.load_installed_apps()
    await writer.install(installation, app)
    first, *_ = await get_installation(installation)
    workflow = get_workflow("read-pushes")
    runs = workflow.manifest.runs
    events = dict(reversed(runs.on_event.items()))
    manifest = workflow.manifest.model_copy(
        update={"runs": runs.model_copy(update={"on_event": events})}
    )
    monkeypatch.setattr(workflow, "manifest", manifest)

    await writer.install(installation, app)

    second, *_ = await get_installation(installation)
    assert second != first
    catalog = await Catalog.of(installation, second)
    shown = catalog.workflows["read-pushes"].manifest.runs.on_event
    assert list(shown) == ["github.repo_pushed", "github.pr_opened"]


async def test_a_start_with_another_declaration_makes_a_release(installation, monkeypatch):
    await writer.install(installation, app)
    first, *_ = await get_installation(installation)
    before = await Catalog.of(installation, first)
    monkeypatch.setattr(get_app("field_notes"), "description", "Another one.")

    await writer.install(installation, app)

    second, previous, generation = await get_installation(installation)
    assert second != first
    assert (previous, generation) == (first, 2)
    after = await Catalog.of(installation, second)
    assert after.apps["field_notes"].description == "Another one."
    assert before.apps["field_notes"].description != "Another one."


async def test_another_build_describes_the_same_release_beside_the_first(installation, monkeypatch):
    await writer.install(installation, app)
    first = await get_installation(installation)
    monkeypatch.setenv("DRUKS_BUILD", "another")
    with pytest.raises(CatalogMissingError, match="Start Druks"):
        await Catalog.current(installation)

    await writer.install(installation, app)

    assert await get_installation(installation) == first
    assert await Catalog.current(installation)
    stamps = await installation.scalar(select(func.count(CatalogRecord.stamp.distinct())))
    assert stamps == 2


async def test_a_read_before_the_first_start_says_so(installation):
    with pytest.raises(NoReleaseError, match="has no release"):
        await Catalog.current(installation)


async def test_a_move_from_a_release_that_is_not_current_changes_nothing(installation):
    await writer.install(installation, app)
    before = await get_installation(installation)
    installation.add(release := Release(made_with="boot"))
    await installation.flush()

    assert not await Installation.move(installation, release.id, parent=None)
    assert await get_installation(installation) == before
    assert await Installation.move(installation, release.id, parent=before[0])


async def test_a_process_reads_its_release_with_no_query(installation):
    await writer.install(installation, app)

    async with record_queries(installation) as queries:
        first = await Catalog.current(installation)
        second = await Catalog.current(installation)

    assert first is second
    assert not [query for query in queries if "FROM installation" in query]


def test_the_stamp_holds_what_druks_toml_turns_off_and_no_other_value():
    settings = get_settings()
    stamp = reader.get_stamp()

    configure_settings(settings.model_copy(update={"services": {"github": {"token": "one"}}}))
    assert reader.get_stamp() == stamp
    configure_settings(settings.model_copy(update={"services": {"github": {"enabled": False}}}))
    assert reader.get_stamp() != stamp
    assert version("druks") not in stamp


async def test_the_catalog_describes_a_python_app(druks_db):
    catalog = await Catalog.current(druks_db)

    field_notes = catalog.apps["field_notes"]
    assert not field_notes.builtin
    assert [subject.key for subject in catalog.subjects_of("field_notes")]
    assert [page.name for page in catalog.pages_of("field_notes")] == [
        page.name for page in get_app("field_notes").pages()
    ]
    assert catalog.subjects["field_notes.note"].table == "field_notes_note"


async def test_a_record_comes_back_from_the_database_as_it_was_described(
    druks_db, manifests, declared_services
):
    for name in ("vendor-review.yaml", "mailgun.yaml"):
        shutil.copy(FOLDER / name, manifests)
    loader.load_installed_apps()

    catalog = await Catalog.current(druks_db)

    described = {(record.record_kind, record.key): record for record in writer.describe(app)}
    stored = {(kind, name): getattr(catalog, f"{kind}s")[name] for kind, name in described}
    assert stored == described
    # A page shows some values in the order of the file.
    tables = list(catalog.apps["vendor_review"].tables)
    assert tables == ["Plan", "Vendor", "Buyer"]
    manifest = catalog.apps["vendor_review"].manifest
    assert manifest == get_app("vendor_review").manifest


async def test_a_secret_setting_has_no_default_in_the_catalog(druks_db):
    catalog = await Catalog.current(druks_db)

    for holder in [*catalog.apps.values(), *catalog.workflows.values()]:
        for field in holder.settings:
            assert field.type != "secret" or field.default is None


async def test_the_writer_refuses_two_tools_of_one_name(monkeypatch):
    api = FastAPI()
    router = APIRouter()

    async def look():
        """Look at the work."""

    router.add_api_route("/looks", look, operation_id="look", tags=["agent"])
    api.include_router(router, prefix="/api/apps/software_factory", tags=["software_factory"])
    create_mcp_app(api)
    other = APIRouter()
    other.add_api_route("/looks", look, operation_id="software_factory_look", tags=["agent"])
    api.include_router(other, prefix="/api/apps/core")

    with pytest.raises(InvalidAgentToolError, match="is also the tool name of"):
        writer.describe(api)


async def test_the_writer_refuses_an_owner_that_is_no_column(declared_apps):
    class Ledger(App):
        name = "catalog_ledger"
        package = "test_catalog"

    class Entry(StoredSubject):
        @hybrid_property
        def owner_id(self):
            return "someone"

    class Post(Workflow):
        subject = Entry

        async def run(self) -> None:
            pass

    with pytest.raises(SubjectOwnerError, match="no column of its table"):
        writer.describe(app)


@pytest.mark.parametrize("rule", ["is_visible_to", "is_owned_by"])
async def test_the_writer_refuses_a_row_with_a_rule_of_its_own(monkeypatch, rule):
    monkeypatch.setattr(Note, rule, classmethod(lambda cls, *values: true()))

    with pytest.raises(SubjectOwnerError, match=f"subject Note with its own {rule}"):
        writer.describe(app)


async def test_the_writer_refuses_the_owner_of_a_subject_with_no_table(declared_apps):
    class Post(App):
        name = "catalog_post"
        package = "test_catalog"

    class Mailbox(Subject):
        @property
        def owner_id(self):
            return "someone"

        @classmethod
        async def list_summaries(cls, account):
            return []

    class Sort(Workflow):
        subject = Mailbox

        async def run(self) -> None:
            pass

    with pytest.raises(SubjectOwnerError, match="Mailbox with an owner_id, but a Subject has no"):
        writer.describe(app)


def test_the_catalog_has_the_default_that_a_factory_gives():
    class Declared(BaseModel):
        labels: list[str] = Field(default_factory=lambda: ["bug"])

    [labels] = writer.describe_settings(Declared)

    assert labels.default == ["bug"]


def test_the_writer_names_a_setting_whose_default_it_cannot_read():
    class Declared(BaseModel):
        size: int = 3
        labels: list[int] = Field(default_factory=lambda values: [values["size"]])

    with pytest.raises(SettingsDeclarationError, match="Declared: .* default of 'labels'"):
        list(writer.describe_settings(Declared))


async def test_the_catalog_names_the_key_column_of_a_row_and_its_type(declared_apps):
    class Yard(App):
        name = "catalog_yard"
        package = "test_catalog"

    class Parcel(StoredSubject):
        id: Mapped[UUID] = mapped_column("parcel_id", primary_key=True)

    table = {"table": "catalog_yard_parcel", "id_column": "parcel_id", "id_type": "uuid"}
    assert writer.describe_table(Parcel) == table
    assert writer.describe_table(Note)["id_type"] == "integer"


@pytest.mark.parametrize(
    ("column_type", "id_type", "row_id", "others"),
    [
        ("integer", "integer", "7", ["8", "nonsense", str(2**31), str(2**63), "9" * 30]),
        ("uuid", "uuid", f"{UUID(int=7)}", [f"{UUID(int=8)}", "nonsense"]),
        ("varchar", "text", "owner/repo#7", ["owner/repo#8"]),
    ],
)
async def test_one_row_is_found_by_the_key_of_its_table(
    druks_db, column_type, id_type, row_id, others
):
    await druks_db.execute(text(f"CREATE TEMP TABLE crates (id {column_type} PRIMARY KEY)"))
    await druks_db.execute(text(f"INSERT INTO crates VALUES ('{row_id}')"))
    subject = records.SubjectRecord(
        app="depot",
        subject_type="crate",
        table="crates",
        id_type=id_type,
        owner=records.Owner(rule="shared"),
        has_page=True,
    )
    catalog = await Catalog.current(druks_db)

    assert await subject.has_row(druks_db, row_id, catalog)
    for other in others:
        assert not await subject.has_row(druks_db, other, catalog)

    session = AsyncMock()
    await subject.has_row(session, row_id, catalog)
    [statement] = session.scalar.await_args.args
    sql = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    await druks_db.execute(text("SET LOCAL enable_seqscan = off"))
    plan = (await druks_db.scalars(text(f"EXPLAIN {sql}"))).all()
    assert any("Index Cond" in line for line in plan)
