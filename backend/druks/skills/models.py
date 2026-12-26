from collections.abc import Collection
from datetime import datetime
from pathlib import Path

from sqlalchemy import Boolean, ForeignKey, String, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship

from druks.core.models import Uuid7Pk
from druks.locks import lock
from druks.models import Base
from druks.notifications.models import Notification
from druks.skills.constants import COLLECTION_LOCK_PREFIX
from druks.skills.datastructures import InstalledSkill
from druks.skills.install import FETCH_ERRORS, fetch_collection, parse_source, remove_files

# The source of a collection that an admin uploaded, before the name of its folder.
UPLOAD_SOURCE_PREFIX = "upload:"


class SkillCollection(Base, Uuid7Pk):
    __tablename__ = "skill_collections"

    name: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(String, unique=True)
    # The cause and the time of the last sync, when it failed. The Inbox lists the
    # collection for as long as it has them.
    sync_failure: Mapped[str | None]
    sync_failed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now, onupdate=Base.utc_now)

    skills: Mapped[list["Skill"]] = relationship(
        back_populates="collection",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="Skill.name",
    )

    @classmethod
    async def list_all(cls, session: AsyncSession) -> list["SkillCollection"]:
        return list((await session.execute(select(cls).order_by(cls.name))).scalars())

    @classmethod
    async def get_for_source(cls, session: AsyncSession, source: str) -> "SkillCollection | None":
        result = await session.execute(select(cls).where(cls.source == source))
        return result.scalar_one_or_none()

    @classmethod
    async def get_for_repo(
        cls, session: AsyncSession, host: str, repo: str
    ) -> "SkillCollection | None":
        """The collection that reads ``repo`` on ``host``. The source is the URL as the admin
        typed it, and GitHub and GitLab ignore case in a path, so case does not count."""
        for collection in await cls.list_all(session):
            if not collection.is_upload:
                source_host, source_repo = parse_source(collection.source)
                if source_host == host and source_repo.lower() == repo.lower():
                    return collection
        return None

    @classmethod
    async def sync(
        cls, session: AsyncSession, collection_id: str, skills_dir: Path
    ) -> "SkillCollection | None":
        """Read the repository of the collection again and take its skills. None when the
        collection is gone. Each sync and removal of a collection commits before it lets the
        next one start, so the next reads the skills and files that it left."""
        async with lock(f"{COLLECTION_LOCK_PREFIX}{collection_id}"):
            collection = await session.get(cls, collection_id, populate_existing=True)
            if collection:
                reserved_names = await Skill.installed_names(session) - {
                    skill.name for skill in collection.skills
                }
                try:
                    contents = await fetch_collection(collection.source, skills_dir, reserved_names)
                except FETCH_ERRORS as error:
                    collection.sync_failure = str(error)
                    collection.sync_failed_at = cls.utc_now()
                    await session.commit()
                    raise
                if collection.sync_failed_at:
                    collection.sync_failure = None
                    collection.sync_failed_at = None
                    await session.execute(
                        update(Notification)
                        .where(
                            Notification.collection_id == collection_id,
                            Notification.closed_at.is_(None),
                        )
                        .values(closed_at=cls.utc_now(), updated_at=cls.utc_now())
                    )
                await collection.replace_skills(contents.skills)
                await session.commit()
        return collection

    @classmethod
    async def create(
        cls, session: AsyncSession, *, source: str, name: str, skills: list[InstalledSkill]
    ) -> "SkillCollection":
        collection = cls(source=source, name=name)
        collection.skills = [
            Skill(
                name=skill.name,
                description=skill.description,
                path=skill.path,
                content_hash=skill.content_hash,
            )
            for skill in skills
        ]
        session.add(collection)
        await session.flush()
        return collection

    @property
    def is_upload(self) -> bool:
        return self.source.startswith(UPLOAD_SOURCE_PREFIX)

    async def replace_skills(self, installed: list[InstalledSkill]) -> None:
        """Take the skills of a new read of the source. A kept skill keeps its Enabled
        switch, and a skill that is gone loses its files."""
        installed_skills = {skill.name: skill for skill in installed}
        for skill in list(self.skills):
            installed_skill = installed_skills.pop(skill.name, None)
            if installed_skill:
                if skill.description != installed_skill.description:
                    skill.description = installed_skill.description
                if skill.content_hash != installed_skill.content_hash:
                    skill.content_hash = installed_skill.content_hash
            else:
                remove_files(skill.path)
                self.skills.remove(skill)
        for installed_skill in installed_skills.values():
            self.skills.append(
                Skill(
                    name=installed_skill.name,
                    description=installed_skill.description,
                    path=installed_skill.path,
                    content_hash=installed_skill.content_hash,
                )
            )
        self.updated_at = self.utc_now()
        await self.session.flush()

    async def delete(self) -> None:
        await self.session.delete(self)
        await self.session.flush()


class Skill(Base, Uuid7Pk):
    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(String, unique=True)
    description: Mapped[str] = mapped_column(String, default="")
    collection: Mapped[SkillCollection] = relationship(back_populates="skills", lazy="raise_on_sql")
    collection_id: Mapped[str] = mapped_column(ForeignKey("skill_collections.id"))
    # Disabled skills stay on disk but the delivery projection excludes them
    # from every sandbox upload.
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    path: Mapped[str] = mapped_column(String)
    content_hash: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now, onupdate=Base.utc_now)

    @classmethod
    async def installed_names(cls, session: AsyncSession) -> set[str]:
        return set((await session.execute(select(cls.name))).scalars())

    @classmethod
    async def list_enabled(cls, session: AsyncSession) -> list["Skill"]:
        # The operator's enabled catalog.
        stmt = select(cls).where(cls.enabled.is_(True)).order_by(cls.name)
        return list(await session.scalars(stmt))

    @classmethod
    async def list_delivered(
        cls, session: AsyncSession, requested: Collection[str]
    ) -> list["Skill"]:
        # What one call receives: the enabled skills it named, or the whole enabled
        # catalog when it named none.
        enabled = await cls.list_enabled(session)
        if requested:
            return [skill for skill in enabled if skill.name in requested]
        return enabled

    @classmethod
    async def get(cls, session: AsyncSession, name: str) -> "Skill | None":
        result = await session.execute(select(cls).where(cls.name == name))
        return result.scalar_one_or_none()
