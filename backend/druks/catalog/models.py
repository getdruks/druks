from collections.abc import Iterable
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Self

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Text,
    delete,
    func,
    literal,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.core.models import Uuid7Pk
from druks.models import Base

from .enums import MadeWith, ReleaseState
from .exceptions import ReleaseMovedError, ReleaseNotFoundError

if TYPE_CHECKING:
    from .files import FileSet


# How long a refused release shows why Druks refused it.
REFUSED_DAYS = 30
# Where Postgres tells each process of Druks that there is a new release.
RELEASE_CHANNEL = "druks_release"


class ReleaseCode(Base):
    """The Python packages of a release beside the ones of the image. The id is the digest of
    the set of packages, so two releases with the same packages have the same code."""

    __tablename__ = "release_codes"

    # The image alone: a set with no package.
    IMAGE = sha256().hexdigest()

    id: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def add_image(cls, session: AsyncSession) -> None:
        await session.execute(insert(cls).values(id=cls.IMAGE).on_conflict_do_nothing())


class ManifestText(Base):
    """The text of a manifest file. Releases with the same file share it."""

    __tablename__ = "manifest_texts"

    digest: Mapped[str] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(Text)


class Release(Uuid7Pk, Base):
    """One state of what the installation declares: its manifest files and its code. Only
    ``state`` changes after the insert."""

    __tablename__ = "releases"

    # The release that this one changed. None for the first one.
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("releases.id"), default=None)
    code_id: Mapped[str] = mapped_column(ForeignKey("release_codes.id"), default=ReleaseCode.IMAGE)
    # ``FileSet.digest`` of its files. None for a refused release, which has no files, and for
    # a release from before releases held files.
    files_digest: Mapped[str | None] = mapped_column(default=None)
    state: Mapped[str] = mapped_column(default=ReleaseState.LIVE)
    # The problems of its files: the lines of each file, by the name of the file. For a refused
    # release they say why. For a live one they are the problems that its parent had already.
    problems: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), default=None)
    # None when Druks itself made the release, or the command line.
    made_by: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), default=None
    )
    made_with: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def install(
        cls,
        session: AsyncSession,
        files: "FileSet",
        *,
        parent: str | None,
        made_with: MadeWith,
        made_by: str | None = None,
        problems: dict[str, list[str]] | None = None,
    ) -> Self:
        """Add the release of ``files`` and make it the current one. Raise
        ``ReleaseMovedError`` when ``parent`` is not the current release any more."""
        if await Installation.lock(session) != parent:
            raise ReleaseMovedError(parent)
        release = await cls.add(session, files, parent=parent, made_with=made_with, made_by=made_by)
        release.problems = problems
        if refused := await cls.get_refused_folder(session):
            installed = {file.file_name for file in files.own_files}
            refused.problems = {
                name: lines for name, lines in refused.problems.items() if name not in installed
            }
        await Installation.move(session, release.id, parent=parent)
        return release

    @classmethod
    async def install_agents(
        cls, session: AsyncSession, files: "FileSet", *, parent: "FileSet", made_by: str | None
    ) -> None:
        """``install`` for files that differ from those of ``parent`` only in Agent files. No
        catalog holds an agent, so the release declares what ``parent`` does."""
        if files.digest == parent.digest:
            return
        release = await cls.install(
            session, files, parent=parent.release_id, made_with=MadeWith.API, made_by=made_by
        )
        await CatalogRecord.copy(session, parent.release_id, release.id)

    @classmethod
    async def add(
        cls,
        session: AsyncSession,
        files: "FileSet",
        *,
        parent: str | None,
        made_with: MadeWith,
        made_by: str | None = None,
    ) -> Self:
        """The release of ``files``, with no catalog yet."""
        await ReleaseCode.add_image(session)
        release = cls(
            parent_id=parent,
            files_digest=files.digest,
            made_with=made_with,
            made_by=made_by,
        )
        session.add(release)
        await session.flush()
        if files.files:
            # In one order, so that two inserts of the same texts do not wait for each other.
            texts = dict(sorted((file.digest, file.text) for file in files.files))
            await session.execute(
                insert(ManifestText).on_conflict_do_nothing(),
                [{"digest": digest, "text": text} for digest, text in texts.items()],
            )
            session.add_all(
                ReleaseFile(
                    release_id=release.id,
                    kind=file.kind,
                    name=file.name,
                    file_name=file.file_name,
                    origin=file.origin,
                    digest=file.digest,
                    changed_at=file.changed_at,
                )
                for file in files.files
            )
            await session.flush()
        return release

    @classmethod
    async def refuse(
        cls,
        session: AsyncSession,
        problems: dict[str, list[str]],
        *,
        parent: str | None,
        made_with: MadeWith,
        made_by: str | None,
    ) -> None:
        """Keep why Druks refused a candidate. It never becomes current and holds no file."""
        await ReleaseCode.add_image(session)
        session.add(
            cls(
                parent_id=parent,
                state=ReleaseState.REFUSED,
                problems=problems,
                made_with=made_with,
                made_by=made_by,
            )
        )
        await session.flush()

    @classmethod
    async def reap(cls, session: AsyncSession, *, held: set[str]) -> None:
        """Remove the files and the catalog of each release that is not in ``held`` and that
        is neither the current release nor the one before it, then each text that no release
        has. The row of the release stays, and says who made it and when. A refused release
        goes after ``REFUSED_DAYS``, but the one of the first folder stays while it counts."""
        # A save takes this lock before it shares a text with an older release.
        await Installation.lock(session)
        named = select(Installation.current_release, Installation.previous_release)
        held = {*held, *(await session.execute(named)).one()}
        unused = list(
            await session.scalars(
                select(cls.id).where(cls.state == ReleaseState.LIVE, cls.id.not_in(held - {None}))
            )
        )
        await session.execute(delete(CatalogRecord).where(CatalogRecord.release_id.in_(unused)))
        await session.execute(delete(ReleaseFile).where(ReleaseFile.release_id.in_(unused)))
        await session.execute(
            delete(ManifestText).where(ManifestText.digest.not_in(select(ReleaseFile.digest)))
        )
        await session.execute(
            update(cls).where(cls.id.in_(unused)).values(state=ReleaseState.REMOVED)
        )
        first_folder = await cls.get_refused_folder(session)
        await session.execute(
            delete(cls).where(
                cls.state == ReleaseState.REFUSED,
                cls.created_at < Base.utc_now() - timedelta(days=REFUSED_DAYS),
                cls.id.is_distinct_from(first_folder and first_folder.id),
            )
        )

    @classmethod
    async def get_refused_folder(cls, session: AsyncSession) -> Self | None:
        """The refusal of the folder that ``druks init-db`` read, while a file of that folder
        waits for its install. ``problems`` names each file that waits, also one with no
        problem."""
        refused = await session.scalar(
            select(cls).where(cls.made_with == MadeWith.BOOT, cls.state == ReleaseState.REFUSED)
        )
        # A line of no one file has no name.
        return refused if refused and refused.problems.keys() - {""} else None

    @classmethod
    async def drop_refused_folder(cls, session: AsyncSession) -> None:
        """Forget the files of the first folder that nobody installed."""
        await session.execute(
            delete(cls).where(cls.made_with == MadeWith.BOOT, cls.state == ReleaseState.REFUSED)
        )

    @classmethod
    async def get_live(cls, session: AsyncSession, release_id: str | None) -> Self:
        """The release ``release_id``, or the current one, when Druks still has its files."""
        release_id = release_id or await session.scalar(select(Installation.current_release))
        if not release_id:
            raise ReleaseNotFoundError("There is no release yet. Install a file, or start Druks.")
        release = await session.get(cls, release_id)
        if not release or release.state != ReleaseState.LIVE:
            raise ReleaseNotFoundError(
                f"Druks has no files of the release {release_id}. `druks apps releases` lists "
                "the releases."
            )
        return release

    @classmethod
    async def list_with_makers(cls, session: AsyncSession) -> list[tuple[Self, str | None]]:
        """Each release, newest first, with the name of the person who made it."""
        from druks.accounts.models import Account  # noqa: PLC0415

        rows = await session.execute(
            select(cls, Account.username)
            .outerjoin(Account, Account.id == cls.made_by)
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        return [(release, username) for release, username in rows]


class ReleaseFile(Base):
    """One manifest file of a release."""

    __tablename__ = "release_files"

    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    file_name: Mapped[str]
    origin: Mapped[str]
    digest: Mapped[str] = mapped_column(ForeignKey("manifest_texts.digest"))
    # When the text last changed. A release that does not change a file keeps the time of it.
    changed_at: Mapped[datetime]

    @classmethod
    async def list_digests(
        cls, session: AsyncSession, release_id: str, names: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], str]:
        """The digest of each file of ``names``, pairs of a kind and a name, that the release
        has."""
        rows = await session.execute(
            select(cls.kind, cls.name, cls.digest).where(
                cls.release_id == release_id, tuple_(cls.kind, cls.name).in_(names)
            )
        )
        return {(kind, name): digest for kind, name, digest in rows}


class Installation(Base):
    """The one row that says which release the installation runs."""

    __tablename__ = "installation"
    __table_args__ = (CheckConstraint("id = 1", name="installation_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    current_release: Mapped[str | None] = mapped_column(ForeignKey("releases.id"))
    previous_release: Mapped[str | None] = mapped_column(ForeignKey("releases.id"))
    # One more at each move, so that two moves to one release are two moves.
    generation: Mapped[int] = mapped_column(BigInteger, default=0)
    changed_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def lock(cls, session: AsyncSession) -> str | None:
        """The current release. No other process moves it before this transaction ends."""
        await session.execute(insert(cls).values(id=1).on_conflict_do_nothing())
        return await session.scalar(select(cls.current_release).with_for_update())

    @classmethod
    async def move(cls, session: AsyncSession, release_id: str, *, parent: str | None) -> bool:
        """Make ``release_id`` the current release, when ``parent`` still is. False when
        another release came first. Each process hears of the move when this transaction
        commits."""
        generation = await session.scalar(
            update(cls)
            .where(cls.current_release.is_not_distinct_from(parent))
            .values(
                current_release=release_id,
                previous_release=parent,
                generation=cls.generation + 1,
                changed_at=Base.utc_now(),
            )
            .returning(cls.generation)
        )
        if generation:
            await session.execute(select(func.pg_notify(RELEASE_CHANNEL, str(generation))))
        return bool(generation)


class CatalogRecord(Base):
    """One record of the catalog of a release, as one build of Druks described it."""

    __tablename__ = "catalog_records"

    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="CASCADE"), primary_key=True
    )
    # The build and the druks.toml that the records are of. A process reads its own, and for a
    # run on a release from before an upgrade those of an earlier build.
    stamp: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    # Not JSONB, which sorts the keys. The pages show the events of a workflow in the order of
    # its file.
    record: Mapped[dict] = mapped_column(JSON)

    @classmethod
    async def write(
        cls, session: AsyncSession, release_id: str, stamp: str, rows: list[dict]
    ) -> None:
        """Keep ``rows``, as ``writer.dump`` gives them, as the catalog of the release."""
        added = {"release_id": release_id, "stamp": stamp}
        await session.execute(insert(cls), [row | added for row in rows])

    @classmethod
    async def get_stamp_with(cls, session: AsyncSession, release_id: str, kind: str) -> str | None:
        """A stamp under which the release has the workflow ``kind``."""
        return await session.scalar(
            select(func.min(cls.stamp)).where(
                cls.release_id == release_id, cls.kind == "workflow", cls.name == kind
            )
        )

    @classmethod
    async def list_file_kinds(cls, session: AsyncSession) -> list[str]:
        """The kind of each workflow of a manifest file in the releases that Druks keeps. A run
        of one can go on, also after the file went away."""
        is_of_file = cls.record["is_manifest"].as_boolean()
        kinds = select(cls.name).where(cls.kind == "workflow", is_of_file).distinct()
        return list(await session.scalars(kinds))

    @classmethod
    async def copy(cls, session: AsyncSession, source_id: str, release_id: str) -> None:
        """Give the release the catalog of the release ``source_id``, which declares the same."""
        columns = (cls.stamp, cls.kind, cls.name, cls.record)
        await session.execute(
            insert(cls).from_select(
                ["release_id", *columns],
                select(literal(release_id), *columns).where(cls.release_id == source_id),
            )
        )
