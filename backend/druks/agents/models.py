import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Self

import sqlalchemy
from sqlalchemy import ColumnElement, ForeignKey, Select, func, select, text, union_all
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.hybrid import hybrid_method
from sqlalchemy.orm import Mapped, mapped_column, relationship

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents import constants
from druks.agents.enums import AgentKind
from druks.catalog import Catalog
from druks.catalog.files import FileSet, SourceFile
from druks.catalog.models import Installation, Release
from druks.chat.enums import ConversationKind, ConversationSource, MessageRole
from druks.chat.models import Conversation, Message
from druks.core.models import SoftDelete, Uuid7Pk
from druks.durable.dbos_state import event_expression
from druks.durable.enums import ACTIVE_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.files import File, FileField
from druks.files.models import FileRecord
from druks.harnesses.config import AgentConfig, build_config, check_config
from druks.harnesses.exceptions import AgentConfigError, HarnessNotConnectedError
from druks.harnesses.providers import provider_label
from druks.harnesses.registry import get_harness, get_harnesses
from druks.locks import lock
from druks.manifests import spec
from druks.manifests.constants import RELEASE_LOCK
from druks.manifests.exceptions import ManifestError, Refusal
from druks.manifests.files import AgentFile
from druks.manifests.release_files import ReleaseFiles
from druks.models import Model
from druks.prompts.resolver import render_prompt
from druks.registry import channel_registry
from druks.schedules.models import Schedule
from druks.services.sign_ins import list_sign_in_names
from druks.settings import get_settings
from druks.skills.models import Skill
from druks.user_settings.models import InstallationSettings

if TYPE_CHECKING:
    from druks.catalog.records import AppRecord, WorkflowRecord
    from druks.lessons.models import Lesson


class AgentChannel(Model, Uuid7Pk):
    __tablename__ = "agent_channels"
    __table_args__ = (
        sqlalchemy.UniqueConstraint("agent_id", "source"),
        sqlalchemy.CheckConstraint(
            "(source = 'slack' AND connection_id IS NULL) OR "
            "(source <> 'slack' AND room_id IS NULL)",
            name="agent_channels_address_check",
        ),
    )

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    source: Mapped[ConversationSource]
    room_id: Mapped[str | None] = mapped_column(unique=True)
    connection_id: Mapped[str | None] = mapped_column(
        ForeignKey("vault.id", ondelete="RESTRICT"), unique=True
    )
    instructions: Mapped[str] = mapped_column(sqlalchemy.Text, default="", server_default="")
    guest_apps: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )

    @property
    def address(self) -> str | None:
        """The Slack channel or the number. A channel that waits for one has none."""
        return self.room_id or self.connection_id

    @staticmethod
    def list_guest_apps(catalog: Catalog) -> list["AppRecord"]:
        """The apps that a channel can name: each has a record with a guest field."""
        return [app for app in catalog.apps.values() if app.has_app_file and app.guest_operations]

    @classmethod
    def check_guest_apps(cls, names: list[str], catalog: Catalog) -> None:
        available = {app.name for app in cls.list_guest_apps(catalog)}
        for name in names:
            if name not in available:
                raise ValidationError(
                    f"Guests cannot use {name!r}. Choose an app with a guest field."
                )

    def list_installed_guest_apps(self, catalog: Catalog) -> list["AppRecord"]:
        # A named app that is gone, or that lost its guest field, gives a guest nothing.
        return [app for app in self.list_guest_apps(catalog) if app.name in self.guest_apps]


class Agent(Model, Uuid7Pk, SoftDelete):
    """An agent a person saves with its own instructions, skills, services, harness, model
    and effort. Its owner can use it. Everyone can use it when it is public, and a public
    agent can have no owner. A draft is the form of the agent editor, kept so that Try it
    can run it before a save."""

    __tablename__ = "agents"
    __table_args__ = (
        sqlalchemy.CheckConstraint("kind = 'draft' OR slug IS NOT NULL", name="agents_slug_check"),
        sqlalchemy.CheckConstraint(
            "NOT is_private OR owner_id IS NOT NULL", name="agents_private_owner_check"
        ),
    )

    kind: Mapped[str] = mapped_column(
        default=AgentKind.PUBLISHED, server_default=text("'published'")
    )
    # The published agent that a draft edits. The draft of a new agent has none.
    published_id: Mapped[str | None] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), default=None
    )
    # The saved parent. `list_parents` gives the agent that the agent is shown under now.
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("agents.id", ondelete="RESTRICT"), default=None
    )
    name: Mapped[str]
    # What the file of a workflow names the agent by. An Agent file gives it. For an agent
    # with no file, Druks makes it from the name when it creates the agent. A rename keeps
    # it. A draft has none.
    slug: Mapped[str | None] = mapped_column(default=None)
    # The Agent file of the agent, and the hash of the bytes that Druks loaded or wrote. A
    # save refuses a file with other bytes.
    file_name: Mapped[str | None] = mapped_column(default=None)
    file_hash: Mapped[str | None] = mapped_column(default=None)
    description: Mapped[str]
    instructions: Mapped[str]
    skills: Mapped[list[str]] = mapped_column(JSONB)
    # The services and MCP servers that a box of the agent reaches, by the name that
    # ``list_sign_ins`` gives each one. The box holds the sign-ins of the person that
    # the agent works for.
    services: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    harness: Mapped[str]
    model: Mapped[str]
    # An agent with none runs at the default effort of the installation.
    effort: Mapped[str | None] = mapped_column(default=None)
    owner_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    is_private: Mapped[bool]
    channels: Mapped[list[AgentChannel]] = relationship(
        lazy="selectin", cascade="all, delete-orphan", order_by=AgentChannel.source
    )
    # A channel shows the picture on the agent's replies.
    picture: Mapped[File | None] = FileField()

    @property
    def prompt(self) -> str:
        """What the agent reads in every chat and task: its name, its description, then its
        instructions. A preview in the editor can have no name yet."""
        name = f"You are {self.name}." if self.name else ""
        return "\n\n".join(part for part in (name, self.description, self.instructions) if part)

    async def get_prompt(self, lessons: Sequence["Lesson"]) -> str:
        """``prompt`` with the agent's accepted ``lessons`` after its instructions."""
        if not lessons:
            return self.prompt
        block = await render_prompt("chat/_lessons.md", lessons=lessons)
        return f"{self.prompt}\n\n{block.rstrip()}"

    @hybrid_method
    def is_visible_to(self, account: Account) -> bool:
        """Whether the account can see the agent, and so talk to it. Only its owner sees a
        private one."""
        return not self.is_private or self.owner_id == account.id

    @is_visible_to.inplace.expression
    @classmethod
    def _is_visible_to(cls, account: Account) -> ColumnElement[bool]:
        return sqlalchemy.or_(cls.is_private.is_(False), cls.owner_id == account.id)

    @classmethod
    async def list_public(cls, session: AsyncSession) -> list["Agent"]:
        """The agents that a workflow can work as, by name."""
        return list(
            await session.scalars(
                select(cls)
                .where(cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.is_private.is_(False))
                .order_by(cls.name)
            )
        )

    @classmethod
    async def list_for_account(cls, session: AsyncSession, account: Account) -> list["Agent"]:
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.is_active,
                    cls.kind == AgentKind.PUBLISHED,
                    cls.is_visible_to(account),
                )
                .order_by(cls.name)
            )
        )

    @classmethod
    async def list_parents(cls, session: AsyncSession) -> dict[str, str]:
        """The agent that each agent is shown under now, by the id of the agent. An agent
        is under its parent only while the parent is for Everyone and is a row of its own."""
        public_ids = select(cls.id).where(
            cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.is_private.is_(False)
        )
        rows = await session.execute(
            select(cls.id, cls.parent_id).where(
                cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.parent_id.in_(public_ids)
            )
        )
        saved_parent_ids = {agent_id: parent_id for agent_id, parent_id in rows}
        parent_ids_by_agent = {}
        # A private agent can get a parent while agents name it as theirs. When it is for
        # Everyone again, the saved parents are more than one level deep. An agent that is
        # shown under its parent has no agent under it, so start at the top.
        while top_ids := set(saved_parent_ids.values()) - saved_parent_ids.keys():
            shown_under_top = {
                agent_id: parent_id
                for agent_id, parent_id in saved_parent_ids.items()
                if parent_id in top_ids
            }
            parent_ids_by_agent.update(shown_under_top)
            saved_parent_ids = {
                agent_id: parent_id
                for agent_id, parent_id in saved_parent_ids.items()
                if agent_id not in shown_under_top and parent_id not in shown_under_top
            }
        return parent_ids_by_agent

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, agent_id: str, account: Account
    ) -> "Agent":
        agent = await session.scalar(
            select(cls).where(
                cls.id == agent_id,
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                cls.is_visible_to(account),
            )
        )
        if agent:
            return agent
        raise ObjectNotFound("agent", {"id": agent_id})

    @classmethod
    async def get_for_name(cls, session: AsyncSession, name: str) -> "Agent | None":
        """The agent with this name in any case."""
        return await session.scalar(
            select(cls).where(
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                sqlalchemy.func.lower(cls.name) == sqlalchemy.func.lower(name),
            )
        )

    @classmethod
    async def get_for_slug(cls, session: AsyncSession, slug: str) -> "Agent | None":
        return await session.scalar(
            select(cls).where(cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.slug == slug)
        )

    def get_channel(self, source: str) -> AgentChannel | None:
        return next((channel for channel in self.channels if channel.source == source), None)

    @classmethod
    async def get_for_room(cls, session: AsyncSession, room_id: str) -> "Agent | None":
        return await session.scalar(
            select(cls).join(cls.channels).where(cls.is_active, AgentChannel.room_id == room_id)
        )

    @classmethod
    async def get_for_number(cls, session: AsyncSession, connection_id: str) -> "Agent | None":
        return await session.scalar(
            select(cls)
            .join(cls.channels)
            .where(cls.is_active, AgentChannel.connection_id == connection_id)
        )

    @classmethod
    async def lookup(cls, session: AsyncSession, text: str) -> "Agent | None":
        """The agent whose whole name starts the text, in any case. The longest such
        name wins: "Security engineer" over "Security"."""
        lower_text = sqlalchemy.func.lower(text)
        lower_name = sqlalchemy.func.lower(cls.name)
        # Both sides lower in Postgres. Python lowers "İ" to two characters. Postgres lowers
        # it to one. A mix would never match.
        next_character = sqlalchemy.func.substr(
            lower_text, sqlalchemy.func.length(lower_name) + 1, 1
        )
        return await session.scalar(
            select(cls)
            .where(
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                sqlalchemy.func.starts_with(lower_text, lower_name),
                # "Security engineers" does not name "Security engineer".
                next_character.op("!~")("[[:alnum:]]"),
            )
            .order_by(sqlalchemy.func.length(cls.name).desc())
            .limit(1)
        )

    @classmethod
    def _select_matching(cls, fields: dict[str, object]) -> sqlalchemy.Select[tuple[Self]]:
        return super()._select_matching(fields).where(cls.is_active)

    @classmethod
    async def check_manifest(
        cls,
        session: AsyncSession,
        manifest: spec.Agent,
        *,
        agent: "Agent | None",
    ) -> None:
        """Raise ``ValidationError`` or ``AgentConfigError`` when Druks refuses the Agent file
        ``manifest``. ``agent`` is the agent that has the slug of the file. With no such
        agent, the file makes a new agent."""
        if agent and agent.is_private:
            raise ValidationError(
                f"The agent {manifest.name!r} is for its owner only, and the agent of a file "
                "is for Everyone. Change name in the file."
            )
        other = await cls.get_for_name(session, manifest.label)
        if other and other is not agent:
            raise ValidationError(
                f"An agent named {manifest.label!r} already exists. Change label in the file."
            )
        if not agent:
            settings = await InstallationSettings.get_or_create(session)
            await cls.check_harness(session, settings.default_harness, settings.default_model)
        await cls.get_skills(session, manifest.skills)
        await cls.get_services(session, manifest.services)
        catalog = await Catalog.current(session)
        for channel in manifest.channels.values():
            AgentChannel.check_guest_apps(channel.apps, catalog)

    @classmethod
    async def check_files(
        cls, session: AsyncSession, files: list[AgentFile]
    ) -> AsyncIterator[tuple[AgentFile, "Agent | None", Exception | None]]:
        """Each of ``files`` that Druks can read, with the agent that has its slug, and the
        error of ``check_manifest``. The check of a file comes after the caller took the file
        before it, so it finds the agent that the caller made from that file."""
        for file in files:
            if not file.refusals:
                agent = await cls.get_for_slug(session, file.manifest.name)
                refused = None
                try:
                    await cls.check_manifest(session, file.manifest, agent=agent)
                except (ValidationError, AgentConfigError) as error:
                    refused = error
                yield file, agent, refused

    @classmethod
    async def list_files_to_fix(cls, session: AsyncSession) -> list[AgentFile]:
        """Each Agent file that Druks refuses, that Druks has not loaded, whose parent no
        agent has, or whose agent has a channel with no address, with its problems."""
        rows = await session.execute(
            select(cls.file_name, cls.file_hash).where(cls.is_active, cls.file_name.is_not(None))
        )
        loaded_hashes = {file_name: file_hash for file_name, file_hash in rows}
        files = await ReleaseFiles.list_agent_files(session)
        async for file, agent, error in cls.check_files(session, files):
            if error:
                file.refusals.append(Refusal(str(error)))
                continue
            # The load refused the file for a reason that is no longer true, or the file
            # changed after the load.
            if loaded_hashes.get(file.file_name) != file.source.digest:
                file.refusals.append(
                    Refusal(
                        "Druks has not loaded this file. It loads the file after the next change "
                        "of a file, and at its next start."
                    )
                )
                continue
            parent = file.manifest.parent
            if parent and not await cls.get_for_slug(session, parent):
                file.refusals.append(
                    Refusal(f"No agent has the slug {parent!r}. Correct parent, or remove it.")
                )
            for name, source in constants.FILE_CHANNEL_SOURCES.items():
                channel = agent.get_channel(source)
                if channel and not channel.address:
                    missing = "Slack channel" if source == ConversationSource.SLACK else "number"
                    file.refusals.append(
                        Refusal(
                            f"The channel {name!r} needs a {missing}. An admin selects it on "
                            "the Channels tab of the agent."
                        )
                    )
        return [file for file in files if file.refusals]

    @classmethod
    async def load_files(cls, session: AsyncSession) -> None:
        """Make or change the agent of each Agent file of the current release. A refused file
        changes no agent. A new agent has no owner."""
        async with lock(RELEASE_LOCK):
            file_agents = list(
                await session.scalars(select(cls).where(cls.is_active, cls.file_name.is_not(None)))
            )
            files = await ReleaseFiles.list_agent_files(session)
            parent_slugs_by_agent = {}
            async for file, agent, error in cls.check_files(session, files):
                if error:
                    continue
                manifest = file.manifest
                if agent:
                    agent.name = manifest.label
                    agent.description = manifest.description
                    agent.instructions = manifest.instructions
                    agent.skills = manifest.skills
                    agent.services = manifest.services
                else:
                    settings = await InstallationSettings.get_or_create(session)
                    agent = await cls.create(
                        session,
                        owner=None,
                        slug=manifest.name,
                        name=manifest.label,
                        description=manifest.description,
                        instructions=manifest.instructions,
                        skills=manifest.skills,
                        services=manifest.services,
                        harness=settings.default_harness,
                        model=settings.default_model,
                        is_private=False,
                    )
                for name, declaration in manifest.channels.items():
                    source = constants.FILE_CHANNEL_SOURCES[name]
                    channel = agent.get_channel(source)
                    if not channel:
                        channel = AgentChannel(source=source)
                        agent.channels.append(channel)
                    channel.instructions = declaration.instructions
                    channel.guest_apps = declaration.apps
                agent.file_name = file.file_name
                agent.file_hash = file.source.digest
                parent_slugs_by_agent[agent] = manifest.parent
                # The check of the next file must find the name of this agent.
                await session.flush()
            # An agent has no file when no file of the release names it. A file that Druks cannot
            # read keeps its agent, so that a save on the page does not replace the file.
            slugs = {file.name for file in files}
            refused = {file.file_name for file in files if file.refusals}
            for agent in file_agents:
                if agent.slug not in slugs and agent.file_name not in refused:
                    agent.file_name = None
                    agent.file_hash = None
            # A parent can come from a later file, so the parents come last. A slug that
            # no agent has gives no parent.
            for agent, parent_slug in parent_slugs_by_agent.items():
                agent.parent_id = await session.scalar(
                    select(cls.id).where(
                        cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.slug == parent_slug
                    )
                )
            await session.flush()

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        owner: Account | None,
        name: str,
        description: str,
        instructions: str,
        skills: list[str],
        services: list[str],
        harness: str,
        model: str,
        is_private: bool,
        effort: str | None = None,
        slug: str | None = None,
        parent_id: str | None = None,
        channels: Sequence[dict] = (),
        picture: str | None = None,
    ) -> "Agent":
        owner_id = owner.id if owner else None
        await cls.check_access(session, owner_id=owner_id, is_private=is_private, channels=channels)
        if await cls.get_for_name(session, name):
            raise ValidationError(f"An agent named {name!r} already exists.")
        # An Agent file gives the slug. A name with no letter from a to z and no digit gives
        # the slug "agent".
        slug = slug or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"
        if await cls.get_for_slug(session, slug):
            raise ValidationError(
                f"The name {name!r} gives the slug {slug!r}, and another agent has that "
                "slug. Give the agent another name."
            )
        await cls.check_harness(session, harness, model)
        agent = cls(
            name=name,
            slug=slug,
            description=description,
            instructions=instructions,
            skills=await cls.get_skills(session, skills),
            services=await cls.get_services(session, services),
            harness=harness,
            model=model,
            effort=effort,
            owner_id=owner_id,
            is_private=is_private,
            channels=[],
        )
        # The agent of a file has no owner. load_files gives it its parent and its channels.
        if owner:
            await agent.set_parent(session, editor=owner, parent_id=parent_id)
            await agent.set_picture(session, editor=owner, picture=picture)
            await agent.set_channels(session, editor=owner, channels=channels)
        session.add(agent)
        await session.flush()
        return agent

    @classmethod
    @asynccontextmanager
    async def lock_with_release(
        cls, session: AsyncSession, agent_id: str
    ) -> AsyncIterator["Agent"]:
        """The agent, read again under the lock of the release and the lock of its row. The
        lock of the release comes first, so that two changes of one Agent file cannot wait
        for each other. The lock of the release is free again when the block ends. Do not
        ask for it a second time inside the block."""
        async with lock(RELEASE_LOCK):
            agent = await session.scalar(
                select(cls)
                .where(cls.id == agent_id, cls.is_active)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if agent:
                yield agent
            else:
                raise ObjectNotFound("agent", {"id": agent_id})

    async def read_file(self, session: AsyncSession) -> AgentFile:
        """The Agent file of this agent. Raise ``ValidationError`` when the current release
        does not hold the text that Druks loaded or wrote, so that a save keeps a change that
        someone installed."""
        files = await ReleaseFiles.list_agent_files(session)
        file = next((file for file in files if file.file_name == self.file_name), None)
        if not file or file.source.digest != self.file_hash:
            raise ValidationError(
                f"The file {self.file_name} changed on the server. Druks loads it at its next "
                "start. Then make your change again."
            )
        # A new version of Druks can refuse a file that an older one loaded.
        if file.refusals:
            raise ManifestError(refusals=file.refusals)
        return file

    async def _get_source(self, session: AsyncSession) -> SourceFile:
        """The Agent file with what this agent is now."""
        file = await self.read_file(session)
        loaded = file.manifest
        parent_slug = await session.scalar(
            select(Agent.slug).where(Agent.id == self.parent_id, Agent.is_active)
        )
        # The file can name a parent that no agent has. The save keeps that slug, so that a
        # later start finds the parent when an agent has the slug then.
        has_unknown_parent = loaded.parent and not await Agent.get_for_slug(session, loaded.parent)
        if not parent_slug and has_unknown_parent:
            parent_slug = loaded.parent
        manifest = spec.Agent(
            apiVersion="druks/v1",
            kind="Agent",
            name=self.slug,
            label=self.name,
            description=self.description,
            skills=self.skills,
            services=self.services,
            parent=parent_slug,
            channels={
                name: spec.Channel(instructions=channel.instructions, apps=channel.guest_apps)
                for name, source in constants.FILE_CHANNEL_SOURCES.items()
                if (channel := self.get_channel(source))
            },
            instructions=self.instructions,
        )
        return SourceFile(
            kind="Agent", name=self.slug, file_name=self.file_name, text=manifest.get_text()
        )

    @classmethod
    async def write_files(
        cls, session: AsyncSession, agents: list["Agent"], *, editor: Account
    ) -> None:
        """Install the Agent file of each of ``agents`` that has one, with what the agent is
        now. Raise ``ValidationError`` when someone installed another text after Druks loaded
        the file. The caller holds ``lock_with_release``."""
        agents = [agent for agent in agents if agent.file_name]
        if agents:
            await Installation.lock(session)
            release = await FileSet.current(session)
            sources = [await agent._get_source(session) for agent in agents]
            await Release.install_agents(
                session, release.put(sources), parent=release, made_by=editor.id
            )
            for agent, source in zip(agents, sources, strict=True):
                agent.file_hash = source.digest

    async def update(self, session: AsyncSession, *, editor: Account, **changes) -> None:
        """Set ``changes``. SQLAlchemy writes only the columns that change, so a save puts no
        old value back over a newer one. Making an agent private stops other accounts'
        schedules. Only an admin assigns an owner or changes a channel."""
        async with Agent.lock_with_release(session, self.id):
            owner_id = changes.get("owner_id", self.owner_id)
            is_private = changes.get("is_private", self.is_private)
            if self.file_name and is_private:
                raise ValidationError(
                    "This agent comes from a file on the server, so it is for Everyone."
                )
            if owner_id != self.owner_id and not editor.is_admin:
                raise PermissionDenied("Only an admin can change an agent's owner.")
            await self.check_access(
                session,
                owner_id=owner_id,
                is_private=is_private,
                channels=changes.get("channels", self.channels),
            )
            if "name" in changes:
                other = await Agent.get_for_name(session, changes["name"])
                if other and other.id != self.id:
                    raise ValidationError(f"An agent named {changes['name']!r} already exists.")
            if "harness" in changes or "model" in changes:
                harness = changes.get("harness", self.harness)
                await self.check_harness(session, harness, changes.get("model", self.model))
            if "skills" in changes:
                changes["skills"] = await self.get_skills(session, changes["skills"])
            if "services" in changes:
                changes["services"] = await self.get_services(session, changes["services"])
            freed_ancestor = None
            if "parent_id" in changes:
                freed_ancestor = await self.set_parent(
                    session, editor=editor, parent_id=changes.pop("parent_id")
                )
            if "picture" in changes:
                await self.set_picture(session, editor=editor, picture=changes.pop("picture"))
            # A phone number changes at its provider, which no rollback reaches. So Druks reads
            # both files first, because a file that changed on the server refuses the save.
            changed_agents = [agent for agent in (self, freed_ancestor) if agent]
            for agent in changed_agents:
                if agent.file_name:
                    await agent.read_file(session)
            if "channels" in changes:
                await self.set_channels(session, editor=editor, channels=changes.pop("channels"))
            becomes_private = is_private and not self.is_private
            for field, value in changes.items():
                setattr(self, field, value)
            await Agent.write_files(session, changed_agents, editor=editor)
            if becomes_private:
                for schedule in await Schedule.list_for_agent(session, self.id):
                    if schedule.account_id != owner_id:
                        await schedule.delete()
            await session.flush()

    @classmethod
    async def get_preview(
        cls, session: AsyncSession, account: Account, agent_id: str, *, for_update: bool = False
    ) -> Conversation | None:
        """The account's preview of a draft. ``agent_id`` names the draft, or the published
        agent that the draft edits."""
        statement = (
            select(Conversation)
            .where(
                Conversation.account_id == account.id,
                Conversation.kind == ConversationKind.PREVIEW,
                Conversation.is_active,
                Conversation.agent_id.in_(
                    select(cls.id).where(
                        cls.kind == AgentKind.DRAFT,
                        cls.is_active,
                        sqlalchemy.or_(cls.id == agent_id, cls.published_id == agent_id),
                    )
                ),
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(1)
        )
        if for_update:
            statement = statement.with_for_update(of=Conversation).execution_options(
                populate_existing=True
            )
        return await session.scalar(statement)

    @classmethod
    async def save_draft(
        cls,
        session: AsyncSession,
        *,
        editor: Account,
        agent_id: str | None,
        start_over: bool,
        owner_id: str | None,
        name: str,
        description: str,
        instructions: str,
        skills: list[str],
        services: list[str],
        harness: str,
        model: str,
        effort: str | None,
        is_private: bool,
    ) -> Conversation:
        """Keep the form of the agent editor as a draft, and return the preview
        conversation that runs it. ``agent_id`` names the published agent that the form
        edits, or the draft of a new agent after its first save. ``start_over`` puts an
        empty conversation in the preview's place. The draft must be able to run before
        it answers a message. Only a start over takes a harness or a skill that cannot run,
        or a service that no agent can use."""
        published = None
        conversation = None
        if agent_id:
            # Deletion locks the agent first. This does too.
            agent = await session.scalar(
                select(cls)
                .where(cls.id == agent_id, cls.is_active)
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
            conversation = await cls.get_preview(session, editor, agent_id, for_update=True)
            # A person reaches the draft of a published agent through that agent, and
            # only their own draft of a new one.
            if (
                not agent
                or agent.published_id
                or (agent.kind == AgentKind.DRAFT and not conversation)
                or (agent.kind == AgentKind.PUBLISHED and not agent.is_visible_to(editor))
            ):
                raise ObjectNotFound("agent", {"id": agent_id})
            if agent.kind == AgentKind.PUBLISHED:
                published = agent
                if not editor.can_edit(published):
                    raise PermissionDenied("Only the agent's owner or an admin can preview it.")
        current_owner_id = published.owner_id if published else editor.id
        if owner_id != current_owner_id and not editor.is_admin:
            raise PermissionDenied("Only an admin can change an agent's owner.")
        await cls.check_access(session, owner_id=owner_id, is_private=is_private)
        draft = (
            conversation.agent
            if conversation
            else cls(kind=AgentKind.DRAFT, published_id=published.id if published else None)
        )
        draft.owner_id = owner_id
        draft.name = name
        draft.description = description
        draft.instructions = instructions
        draft.skills = skills
        draft.services = services
        draft.harness = harness
        draft.model = model
        draft.effort = effort
        draft.is_private = is_private
        if not draft.is_visible_to(editor):
            owner = await session.get(Account, owner_id)
            raise PermissionDenied(constants.PRIVATE_AGENT_MESSAGE.format(owner=owner.username))
        if not start_over:
            await cls.check_harness(session, harness, model)
            draft.skills = await cls.get_skills(session, skills)
            draft.services = await cls.get_services(session, services)
        session.add(draft)
        await session.flush()
        if start_over and conversation:
            await conversation.delete()
            conversation = None
        if not conversation:
            conversation = Conversation(account_id=editor.id, kind=ConversationKind.PREVIEW)
            session.add(conversation)
            conversation.agent = draft
        await session.flush()
        return conversation

    @staticmethod
    async def check_access(
        session: AsyncSession,
        *,
        owner_id: str | None,
        is_private: bool,
        channels: Sequence[dict | AgentChannel] = (),
    ) -> None:
        """The owner is an operator account. A private agent has one, and no channel."""
        if is_private and channels:
            raise ValidationError("Only an agent for Everyone can have a channel.")
        if owner_id:
            owner = await session.get(Account, owner_id)
            if not owner or owner.kind != AccountKind.OPERATOR:
                raise ValidationError("Choose an operator account as the owner.")
        elif is_private:
            raise ValidationError("A private agent needs an owner. Choose an operator account.")

    async def set_parent(
        self, session: AsyncSession, *, editor: Account, parent_id: str | None
    ) -> "Agent | None":
        """Only an account that can change the parent too gives an agent a new parent.
        Return the agent whose parent this change removed to end a circle, when there is
        one. The caller writes the Agent file of that agent."""
        parent_ids_by_agent = await Agent.list_parents(session)
        # A form sends the parent that the agent is under now. That is none while the agent
        # is not shown under its saved parent, and the saved parent stays.
        if parent_id in (self.parent_id, parent_ids_by_agent.get(self.id)):
            return None
        freed_ancestor = None
        if parent_id:
            if parent_id == self.id:
                raise ValidationError("An agent cannot be shown under itself.")
            parent = await Agent.get_for_account(session, parent_id, editor)
            if parent.is_private:
                raise ValidationError("Only an agent for Everyone can have agents shown under it.")
            if not editor.can_edit(parent):
                raise PermissionDenied(
                    f"Only the owner of {parent.name!r} or an admin can show an agent under it."
                )
            if parent_id in parent_ids_by_agent:
                raise ValidationError(
                    f"{parent.name!r} is shown under another agent, so no agent can be shown "
                    "under it."
                )
            if self.id in parent_ids_by_agent.values():
                raise ValidationError(
                    "Other agents are shown under this agent, so it cannot be shown under "
                    "another agent. Some of them can be private to their owner."
                )
            # Saved parents that do not apply now can lead from the chosen parent back to this
            # agent. Agents that name each other in a circle are shown under no agent. Agent
            # files can also give a circle of other agents, so stop at an agent seen before.
            ancestor = parent
            seen_ids = set()
            while (
                ancestor.parent_id and ancestor.parent_id != self.id and ancestor.id not in seen_ids
            ):
                seen_ids.add(ancestor.id)
                ancestor = await session.get(Agent, ancestor.parent_id)
            # A new agent has no id yet, and no agent is shown under it.
            if ancestor.parent_id and ancestor.parent_id == self.id:
                await session.refresh(ancestor, with_for_update=True)
                ancestor.parent_id = None
                freed_ancestor = ancestor
        self.parent_id = parent_id
        return freed_ancestor

    async def set_channels(
        self, session: AsyncSession, *, editor: Account, channels: Sequence[dict]
    ) -> None:
        """Replace the agent's channels. A source that stays keeps its row, because
        SQLAlchemy inserts a new row before it deletes the old one of the same source."""
        saved = {channel.source: channel for channel in self.channels}
        requested = {values["source"]: dict(values) for values in channels}
        if len(requested) != len(channels):
            raise ValidationError("Two channels have the same source. Choose one.")
        # A read gives only the apps that are installed. A save that sends them back
        # changes nothing, so the channel keeps the name of an app that is gone.
        catalog = await Catalog.current(session)
        for source in requested.keys() & saved.keys():
            installed = [app.name for app in saved[source].list_installed_guest_apps(catalog)]
            if requested[source].get("guest_apps") == installed:
                del requested[source]["guest_apps"]
        is_changed = saved.keys() != requested.keys() or any(
            name == "sid" or getattr(saved[source], name) != value
            for source, values in requested.items()
            for name, value in values.items()
        )
        if is_changed and not editor.is_admin:
            raise PermissionDenied("Only an admin can change an agent's channels.")
        for source, values in requested.items():
            AgentChannel.check_guest_apps(values.get("guest_apps", []), catalog)
            room_id = values.get("room_id")
            connection_id = values.get("connection_id")
            has_address = room_id or connection_id or values.get("sid")
            if source in saved and saved[source].address and not has_address:
                raise ValidationError(
                    "This channel has an address. Select another address or remove the channel."
                )
            if room_id:
                other = await Agent.get_for_room(session, room_id)
                if other and other.id != self.id:
                    raise ValidationError(f"The channel already belongs to {other.name!r}.")
            elif connection_id and source == ConversationSource.WHATSAPP:
                other = await Agent.get_for_number(session, connection_id)
                if other and other.id != self.id:
                    raise ValidationError(f"The number already belongs to {other.name!r}.")
        phone = requested.get(ConversationSource.CALL)
        if phone and (sid := phone.pop("sid", None)):
            calls = channel_registry.get(ConversationSource.CALL)
            connection = await calls.link_number(session, sid=sid)
            await self.unlink_phone_number(session)
            phone["connection_id"] = connection.id
        elif phone:
            current = saved.get(ConversationSource.CALL)
            if (current and current.connection_id) != phone.get("connection_id"):
                raise ValidationError(
                    "This agent does not have that phone number. Choose a free number."
                )
        else:
            await self.unlink_phone_number(session)
        for source, channel in saved.items():
            if source not in requested:
                self.channels.remove(channel)
        for source, values in requested.items():
            if source in saved:
                for name, value in values.items():
                    setattr(saved[source], name, value)
            else:
                self.channels.append(AgentChannel(**values))

    async def unlink_phone_number(self, session: AsyncSession) -> None:
        channel = self.get_channel(ConversationSource.CALL)
        if channel and channel.connection_id:
            calls = channel_registry.get(ConversationSource.CALL)
            await calls.unlink_number(session, channel.connection_id)

    async def set_picture(
        self, session: AsyncSession, *, editor: Account, picture: str | None
    ) -> None:
        if picture and picture != (self.picture and self.picture.id):
            record = await session.get(FileRecord, picture)
            # The picture gets a public address. It must be a file that the editor uploaded.
            if not record or record.deleted_at or record.uploaded_by != editor.id:
                raise ValidationError(f"File {picture!r} is not a file you uploaded.")
            if record.content_type not in constants.PICTURE_CONTENT_TYPES:
                raise ValidationError(
                    f"{record.name} is not a png, jpg or gif image. Choose one of these types."
                )
            self.picture = File(
                id=record.id, name=record.name, size=record.size, content_type=record.content_type
            )
        elif not picture:
            self.picture = None

    async def delete(self, editor: Account | None = None) -> None:
        session = self.session
        # Lock agent, chats, messages, questions, then schedules (newest first) to
        # agree with chat replies and schedule changes and prevent deadlocks.
        # A "Try it" draft has no file. It takes only the lock of its row, because the
        # delete of its agent holds the row of the agent and the lock of the release is
        # free again by then: a second wait for that lock could wait on a save of the agent.
        if self.kind == AgentKind.PUBLISHED:
            async with Agent.lock_with_release(session, self.id):
                await self.unlink_phone_number(session)
                if self.file_name:
                    await Installation.lock(session)
                    release = await FileSet.current(session)
                    await Release.install_agents(
                        session,
                        release.drop(self.file_name),
                        parent=release,
                        made_by=editor and editor.id,
                    )
                    self.file_name = None
                    self.file_hash = None
        elif not await session.scalar(
            select(Agent.id).where(Agent.id == self.id, Agent.is_active).with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.id})
        conversations = list(
            await session.scalars(
                select(Conversation)
                .where(Conversation.agent_id == self.id, Conversation.is_active)
                .order_by(Conversation.id)
                .with_for_update(of=Conversation)
            )
        )
        self.deleted_at = self.utc_now()
        self.channels.clear()
        for conversation in conversations:
            await conversation.delete()
        schedules = list(
            await session.scalars(
                select(Schedule)
                .where(Schedule.agent_id == self.id, Schedule.is_active)
                .order_by(Schedule.created_at.desc(), Schedule.id.desc())
            )
        )
        for schedule in schedules:
            await schedule.delete()
        for conversation in conversations:
            if conversation.kind != ConversationKind.PREVIEW:
                await conversation.cancel_runs(failure="The agent was deleted.")
        # A run that a schedule for a room started has no conversation until it reports.
        for run in await session.scalars(
            select(Run).where(
                Run.schedule_id.in_([schedule.id for schedule in schedules]),
                Run.conversation_id.is_(None),
                Run.state.in_(ACTIVE_STATES),
            )
        ):
            await run.cancel(failure="The agent was deleted.", is_operator_stop=True)
        for draft in await session.scalars(
            select(Agent).where(Agent.published_id == self.id, Agent.is_active).order_by(Agent.id)
        ):
            await draft.delete()

    async def get_billing(self, session: AsyncSession) -> dict:
        await self.check_harness(session, self.harness, self.model)
        config = await self.get_config(session)
        label = await provider_label(session, self.model.partition("/")[0])
        account = None
        if config.charged_account_id:
            account = await session.get(Account, config.charged_account_id)
        return {"method": config.billing, "provider_label": label, "account": account}

    async def get_usage(self, session: AsyncSession, account: Account) -> dict:
        needs_answer = Run.needs_answer_from(account, await Catalog.current(session))
        counts = (
            await session.execute(
                select(
                    func.count().filter(Run.state == RunState.RUNNING).label("running"),
                    func.count().filter(Run.state == RunState.PARKED).label("waiting"),
                    func.count().filter(needs_answer).label("waiting_for_you"),
                ).where(
                    Run.conversation_id.in_(
                        select(Conversation.id).where(
                            Conversation.agent_id == self.id,
                            Conversation.is_active,
                        )
                    ),
                    Run.state.in_(ACTIVE_STATES),
                )
            )
        ).one()
        # A call counts for deletion, but only a coworker can lose access.
        participants = await session.scalars(
            select(Account)
            .select_from(Conversation)
            .outerjoin(Conversation.account.and_(Account.kind == AccountKind.OPERATOR))
            .where(Conversation.agent_id == self.id, Conversation.is_active)
            .order_by(Conversation.created_at, Conversation.id)
        )
        return {
            "conversations": [{"account": person} for person in participants],
            "schedules": await Schedule.list_for_agent(session, self.id),
            "runs": counts,
        }

    @classmethod
    async def list_workflows(
        cls,
        session: AsyncSession,
        agents: Sequence["Agent"],
        *,
        workflows: Sequence["WorkflowRecord"],
    ) -> dict[str, list["WorkflowRecord"]]:
        """Each of ``workflows`` that works as one of ``agents``, by the id of the agent. A
        workflow whose file names an agent works as that agent. A workflow that reads its
        agent from a value works as each agent that it recorded."""
        ids_by_slug = {agent.slug: agent.id for agent in agents}
        workflows_by_agent = {agent.id: [] for agent in agents}
        readers = {}
        for workflow in workflows:
            # Only the workflow of a manifest file names an agent.
            manifest = workflow.manifest
            if manifest and manifest.agent_read:
                readers[workflow.kind] = workflow
            elif manifest and manifest.agent in ids_by_slug:
                workflows_by_agent[ids_by_slug[manifest.agent]].append(workflow)
        agent_id = event_expression(Run.id, constants.AGENT_EVENT)
        records = await session.execute(
            select(Run.kind, agent_id)
            .where(Run.kind.in_(readers), agent_id.in_(workflows_by_agent))
            .distinct()
            .order_by(Run.kind)
        )
        for kind, recorded_id in records:
            workflows_by_agent[recorded_id].append(readers[kind])
        return workflows_by_agent

    @staticmethod
    def _select_agent_workflow_runs(
        agents: Sequence["Agent"],
        workflows: Sequence["WorkflowRecord"],
        since: datetime,
        *columns: ColumnElement,
    ) -> Select:
        """The id of the agent, then ``columns``, of each run since ``since`` of one of
        ``workflows`` that recorded one of ``agents`` as its agent."""
        agent_id = event_expression(Run.id, constants.AGENT_EVENT)
        return (
            select(agent_id.label("workflow_agent_id"), *columns)
            .select_from(Run)
            .outerjoin(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Run.is_run_of(workflows),
                agent_id.in_([agent.id for agent in agents]),
                # A chat with an agent counts the runs that it starts for that agent.
                Conversation.agent_id.is_(None),
                Run.created_at >= since,
            )
        )

    @classmethod
    async def list_costs(
        cls,
        session: AsyncSession,
        agents: Sequence["Agent"],
        *,
        workflows: Sequence["WorkflowRecord"],
        since: datetime,
    ) -> dict[str, float]:
        """The chat and run cost of each of ``agents`` since ``since``, by the id of the agent.
        A run counts when it is of one of ``workflows``. A run that recorded an agent as its
        agent costs that agent."""
        agent_ids = [agent.id for agent in agents]
        runs = (
            select(Conversation.agent_id, func.coalesce(func.sum(AgentCall.cost_usd), 0.0))
            .join(Run, Run.id == AgentCall.run_id)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Run.is_run_of(workflows),
                Run.created_at >= since,
            )
            .group_by(Conversation.agent_id)
        )
        turns = (
            select(Conversation.agent_id, func.coalesce(func.sum(Message.cost_usd), 0.0))
            .join(Message, Message.conversation_id == Conversation.id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Message.created_at >= since,
            )
            .group_by(Conversation.agent_id)
        )
        agent_workflow_runs = (
            cls._select_agent_workflow_runs(
                agents, workflows, since, func.coalesce(func.sum(AgentCall.cost_usd), 0.0)
            )
            .join(AgentCall, AgentCall.run_id == Run.id)
            .group_by("workflow_agent_id")
        )
        costs = dict.fromkeys(agent_ids, 0.0)
        for statement in (runs, turns, agent_workflow_runs):
            for agent_id, cost in await session.execute(statement):
                costs[agent_id] += cost
        return costs

    @classmethod
    async def list_activity(
        cls,
        session: AsyncSession,
        agents: Sequence["Agent"],
        *,
        workflows: Sequence["WorkflowRecord"],
        since: datetime,
    ) -> dict[str, dict]:
        """Counts and the last ask of each of ``agents`` since ``since``, by the id of the
        agent, without conversation content. A person asks with a non-internal user message,
        a run of one of ``workflows`` from the chat, or a run of one of ``workflows`` that
        recorded the agent as its agent. ``runs`` counts each."""
        agent_ids = [agent.id for agent in agents]
        runs = (
            select(Conversation.agent_id, Run.account_id, Run.created_at)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Run.is_run_of(workflows),
                Run.created_at >= since,
            )
        )
        messages = (
            select(Conversation.agent_id, Conversation.account_id, Message.created_at)
            .join(Message, Message.conversation_id == Conversation.id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Message.role == MessageRole.USER,
                Message.is_internal.is_(False),
                Message.created_at >= since,
            )
        )
        agent_workflow_runs = cls._select_agent_workflow_runs(
            agents, workflows, since, Run.account_id, Run.created_at
        )
        asks = union_all(messages, runs, agent_workflow_runs).subquery()
        costs = await cls.list_costs(session, agents, workflows=workflows, since=since)
        activity = {
            agent_id: {"runs": 0, "people": 0, "last_ask_at": None, "cost_usd": costs[agent_id]}
            for agent_id in agent_ids
        }
        for row in await session.execute(
            select(
                asks.c.agent_id,
                func.count().label("runs"),
                func.count(sqlalchemy.distinct(asks.c.account_id)).label("people"),
                func.max(asks.c.created_at).label("last_ask_at"),
            ).group_by(asks.c.agent_id)
        ):
            activity[row.agent_id].update(
                runs=row.runs, people=row.people, last_ask_at=row.last_ask_at
            )
        return activity

    @property
    def picture_url(self) -> str | None:
        """The address a channel's servers fetch the picture from, with no sign-in."""
        if self.picture:
            return f"{get_settings().urls.webhook_base}/media/{self.picture.id}"

    async def get_config(self, session: AsyncSession) -> AgentConfig:
        """A private agent runs on its owner's subscription, or on the install's API key when
        its harness takes no subscription. A public agent runs on the install's API key or,
        without one, on the unattended account's subscription."""
        harness = get_harness(self.harness)
        if self.is_private and "subscription" in harness.billing_options:
            return await self._build_config(
                session, account_id=self.owner_id, billing="subscription"
            )
        if self.is_private:
            return await self._build_config(session, account_id=self.owner_id, billing="api_key")
        try:
            return await self._build_config(session, account_id=None, billing="api_key")
        except HarnessNotConnectedError as error:
            no_key = error
        try:
            return await self._build_config(session, account_id=None, billing="subscription")
        except AgentConfigError:
            # The API key attempt already checked that the harness runs the model. A config
            # error here says only that the harness takes no subscription.
            raise no_key from None
        except HarnessNotConnectedError as error:
            label = await provider_label(session, self.model.partition("/")[0])
            raise HarnessNotConnectedError(
                f"add the {label} API key, or connect the unattended account's {label} "
                "subscription, in Settings → Providers."
            ) from error

    async def list_enabled_skills(self, session: AsyncSession) -> list[str]:
        """The picked skills that are still enabled in Settings → Skills."""
        enabled_names = {skill.name for skill in await Skill.list_enabled(session)}
        return [name for name in self.skills if name in enabled_names]

    async def _build_config(
        self, session: AsyncSession, *, account_id: str | None, billing: str
    ) -> AgentConfig:
        """The agent's harness, model and effort on this billing, with the installation's
        other execution defaults. No account id means the unattended account."""
        settings = await InstallationSettings.get_or_create(session)
        return await build_config(
            session,
            account_id,
            harness_name=self.harness,
            model=self.model,
            billing=billing,
            effort=self.effort or settings.default_effort,
            timeout=settings.default_timeout,
            fast_mode=settings.fast_mode,
            # A public agent runs on a subscription that is not the asker's. It loads no apps.
            include_apps=settings.include_apps and self.is_private,
        )

    @staticmethod
    async def check_harness(session: AsyncSession, harness: str, model: str) -> None:
        """The harness must run the model, and Chat must run on it."""
        harness_class = await check_config(session, harness, model, billing="api_key")
        if not harness_class.adapter_command:
            adapters = ", ".join(
                installed_harness.name
                for installed_harness in get_harnesses()
                if installed_harness.adapter_command
            )
            raise ValidationError(
                f"An agent answers in Chat, and Chat runs on {adapters}. Pick one of them."
            )

    @staticmethod
    async def get_skills(session: AsyncSession, names: list[str]) -> list[str]:
        """The names, each one time. Each skill must be enabled in Settings → Skills."""
        enabled_names = {skill.name for skill in await Skill.list_enabled(session)}
        for name in names:
            if name not in enabled_names:
                raise ValidationError(
                    f"Skill {name!r} is not enabled. Enable it in Settings → Skills."
                )
        return list(dict.fromkeys(names))

    @staticmethod
    async def get_services(session: AsyncSession, names: list[str]) -> list[str]:
        """The names, each one time. An agent lists only what ``list_sign_ins`` names: a
        service with a sign-in, or an enabled MCP server."""
        known_names = await list_sign_in_names(session)
        for name in names:
            if name not in known_names:
                raise ValidationError(
                    f"An agent cannot list {name!r}. It is not a service with a sign-in or "
                    "an enabled MCP server. Remove it from the agent's services."
                )
        return list(dict.fromkeys(names))


sqlalchemy.Index(
    "agents_name_lower_key",
    sqlalchemy.func.lower(Agent.name),
    unique=True,
    postgresql_where=text("deleted_at IS NULL AND kind = 'published'"),
)
sqlalchemy.Index(
    "agents_slug_key",
    Agent.slug,
    unique=True,
    postgresql_where=text("deleted_at IS NULL AND kind = 'published'"),
)
