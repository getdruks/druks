import enum
import logging
from pathlib import Path
from typing import Literal

import pytest
from alembic import command
from alembic.autogenerate import render_python_code
from alembic.config import Config
from alembic.operations import ops
from druks.alembic_support import _render_item
from druks.apps import App
from druks.database import make_app_migration
from druks.files import File, FileField
from druks.models import Base
from druks.testing import TEST_DATABASE_URL
from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table, create_engine
from sqlalchemy.orm import Mapped, mapped_column, relationship

# The real platform ``alembic.ini`` — its script_location is the one shared env.py
# that serves every app. These tests run a synthetic app's revisions through it
# from an external version_locations, proving the target shape: shared env, the
# app's own version_locations and version_table, isolated from core's history.
_ALEMBIC_INI = Path(__file__).resolve().parent.parent / "druks" / "alembic.ini"


class MigrationProbeFile(Base):
    __tablename__ = "migration_probe_files"
    __module__ = "migration_probe.models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    image: Mapped[File] = FileField()


class ChoiceProbeStatus(enum.StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class ChoiceProbe(Base):
    __tablename__ = "choice_probe_rows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[ChoiceProbeStatus]
    tone: Mapped[Literal["calm", "loud"]]


_BASELINE = """\
import sqlalchemy as sa
from alembic import op

revision = "ext0001"
down_revision = None


def upgrade() -> None:
    op.create_table("ext_probe", sa.Column("id", sa.Integer, primary_key=True))


def downgrade() -> None:
    op.drop_table("ext_probe")
"""


def _versions_dir(tmp_path) -> Path:
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "0001_baseline.py").write_text(_BASELINE)
    return versions


def _config(versions, *, version_table, target_metadata=None) -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("version_locations", str(versions))
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    config.attributes["version_table"] = version_table
    if target_metadata is not None:
        config.attributes["target_metadata"] = target_metadata
    return config


def _drop(conn) -> None:
    conn.exec_driver_sql("DROP TABLE IF EXISTS ext_probe, alembic_version_ext, alembic_version")


def test_app_upgrade_runs_through_platform_env_with_its_own_version_table(tmp_path):
    """An app's revisions, run through the shared platform env from an external
    ``version_locations``, track their head in the app's own
    ``alembic_version_<app>`` — so a foreign head in core's default table doesn't
    derail them, and core's own scripts (the env's default ``versions/``) don't
    leak in."""
    versions = _versions_dir(tmp_path)
    engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        _drop(conn)
        # Core already at head: the shared default table holds a revision the app's
        # own history has never heard of.
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num varchar(32) NOT NULL)")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('b7e4f0a1c2d3')")
    try:
        command.upgrade(_config(versions, version_table="alembic_version_ext"), "head")
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT to_regclass('ext_probe')").scalar()
            assert (
                conn.exec_driver_sql("SELECT version_num FROM alembic_version_ext").scalar()
                == "ext0001"
            )
            # Core's default table is untouched — version_locations replaced the
            # default, so core's own scripts never ran in the app's pass.
            assert (
                conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
                == "b7e4f0a1c2d3"
            )
    finally:
        with engine.connect() as conn:
            _drop(conn)
        engine.dispose()


def test_an_in_process_upgrade_keeps_the_log_that_the_process_set_up(tmp_path, caplog):
    """druks init-db sets up its log before it migrates, so the shared env leaves that
    log alone: with log_format = "json", the migration's lines come out as JSON too."""
    caplog.set_level(logging.INFO)
    versions = _versions_dir(tmp_path)
    engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        _drop(conn)
    try:
        command.upgrade(_config(versions, version_table="alembic_version_ext"), "head")

        assert "Running upgrade  -> ext0001" in caplog.text
    finally:
        with engine.connect() as conn:
            _drop(conn)
        engine.dispose()


def test_app_autogenerate_scopes_to_the_app_metadata(tmp_path):
    """``revision --autogenerate`` through the platform env diffs only the scoped
    metadata against the live DB and writes the revision into the app's own
    ``versions/`` — reflected tables it doesn't own are left alone."""
    versions = _versions_dir(tmp_path)
    engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        _drop(conn)
    try:
        # Baseline applied: the DB has ext_probe(id) at the app's head.
        command.upgrade(_config(versions, version_table="alembic_version_ext"), "head")

        scoped = MetaData()
        Table("ext_probe", scoped, Column("id", Integer, primary_key=True), Column("note", String))
        before = set(versions.glob("*.py"))
        command.revision(
            _config(versions, version_table="alembic_version_ext", target_metadata=scoped),
            message="add note",
            autogenerate=True,
        )
        (generated,) = set(versions.glob("*.py")) - before
        body = generated.read_text()
        assert "add_column" in body
        assert "note" in body
        # Only ext_probe is diffed; the reflected version table isn't dropped.
        assert "drop_table" not in body
    finally:
        with engine.connect() as conn:
            _drop(conn)
        engine.dispose()


def test_file_field_autogenerates_and_upgrades_with_the_platform_foreign_key(
    _druks_schema, tmp_path, monkeypatch, declared_apps
):
    """An app migration renders FileField as a String FK without owning the files table."""
    engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    package_dir = tmp_path / "migration_probe"
    versions = package_dir / "migrations" / "versions"
    versions.mkdir(parents=True)

    class MigrationProbe(App):
        name = "migration_probe"
        package = "migration_probe"

    monkeypatch.setattr(MigrationProbe, "package_dir", classmethod(lambda cls: package_dir))
    monkeypatch.setattr("druks.database.get_app", lambda name: MigrationProbe)

    with engine.connect() as connection:
        connection.exec_driver_sql(
            "DROP TABLE IF EXISTS migration_probe_files, alembic_version_migration_probe"
        )
        connection.commit()
    try:
        make_app_migration(
            "migration_probe",
            "add file reference",
            TEST_DATABASE_URL,
        )
        [revision] = versions.glob("*.py")
        body = revision.read_text()
        assert "create_table('migration_probe_files'" in body
        assert "sa.String()" in body
        assert "sa.ForeignKeyConstraint(['image'], ['files.id']" in body
        # Only the app's own table: files and everything it names ride along to
        # resolve foreign keys, and nothing more.
        assert body.count("create_table(") == 1

        command.upgrade(
            _config(
                versions,
                version_table="alembic_version_migration_probe",
            ),
            "head",
        )
        with engine.connect() as connection:
            foreign_key = connection.exec_driver_sql(
                "SELECT ccu.table_name || '.' || ccu.column_name "
                "FROM information_schema.table_constraints tc "
                "JOIN information_schema.constraint_column_usage ccu "
                "ON ccu.constraint_name = tc.constraint_name "
                "WHERE tc.table_name = 'migration_probe_files' "
                "AND tc.constraint_type = 'FOREIGN KEY'"
            ).scalar()
            assert foreign_key == "files.id"
    finally:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                "DROP TABLE IF EXISTS migration_probe_files, alembic_version_migration_probe"
            )
        engine.dispose()


class LongerPrefixNote(Base):
    __tablename__ = "x_more_note"
    __module__ = "x_more.models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


x_note_tags = Table(
    "x_note_tags",
    Base.metadata,
    Column("note_id", ForeignKey("x_note.id"), primary_key=True),
    Column("tag_id", ForeignKey("x_tag.id"), primary_key=True),
)


class ShorterPrefixTag(Base):
    __tablename__ = "x_tag"
    # The package of the app itself declares this one.
    __module__ = "x"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class ShorterPrefixNote(Base):
    __tablename__ = "x_note"
    __module__ = "x.models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tags: Mapped[list[ShorterPrefixTag]] = relationship(secondary=x_note_tags)


@pytest.fixture
def x_app(tmp_path, monkeypatch, declared_apps):
    """The folder of the migrations of the app 'x'. Its package holds the models of
    the module 'x.models'."""
    package_dir = tmp_path / "x"
    package_dir.mkdir()

    class X(App):
        name = "x"
        package = "x"

    monkeypatch.setattr(X, "package_dir", classmethod(lambda cls: package_dir))
    monkeypatch.setattr("druks.database.get_app", lambda name: X)
    engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.exec_driver_sql(
            "DROP TABLE IF EXISTS x_note_tags, x_note, x_tag, x_more_note, alembic_version_x"
        )
    engine.dispose()
    return package_dir / "migrations" / "versions"


def test_an_app_migration_takes_the_tables_that_the_package_of_the_app_declares(
    _druks_schema, x_app
):
    make_app_migration("x", "add notes", TEST_DATABASE_URL)

    [revision] = x_app.glob("*.py")
    body = revision.read_text()
    assert "create_table('x_note'" in body
    assert "create_table('x_tag'" in body
    assert "create_table('x_note_tags'" in body
    assert "x_more_note" not in body


@pytest.mark.parametrize("flags", [{"builtin": True}, {"prefix_tables": False}])
def test_an_app_migration_refuses_an_app_whose_tables_are_in_the_migrations_of_druks(
    tmp_path, monkeypatch, declared_apps, flags
):
    package_dir = tmp_path / "y"
    package_dir.mkdir()
    Y = type("Y", (App,), {"name": "y", "package": "y", **flags})
    monkeypatch.setattr(Y, "package_dir", classmethod(lambda cls: package_dir))
    monkeypatch.setattr("druks.database.get_app", lambda name: Y)

    with pytest.raises(ValueError, match="migrations of Druks hold the tables"):
        make_app_migration("y", "add notes", TEST_DATABASE_URL)

    assert not (package_dir / "migrations").exists()


def test_an_app_migration_refuses_a_table_with_its_prefix_that_no_model_declares(
    _druks_schema, x_app
):
    orphan = Table("x_orphan", Base.metadata, Column("id", Integer, primary_key=True))
    try:
        with pytest.raises(ValueError, match="No model declares the table 'x_orphan'"):
            make_app_migration("x", "add notes", TEST_DATABASE_URL)
    finally:
        Base.metadata.remove(orphan)


def test_choice_columns_render_no_check_beside_their_type():
    """A StrEnum or Literal column's type emits its own CHECK."""
    upgrade = ops.UpgradeOps([ops.CreateTableOp.from_table(ChoiceProbe.__table__)])
    assert "CheckConstraint" not in render_python_code(upgrade, render_item=_render_item)
