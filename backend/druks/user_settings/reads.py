from typing import TYPE_CHECKING

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from druks.apps.settings import field_live_choices
from druks.catalog import Catalog
from druks.settings import get_settings

from .models import InstallationSettings, SettingsOverride
from .schemas import (
    AppSettingsResponse,
    InstructionSettingResponse,
    SettingsFieldResponse,
    WorkflowSettingsResponse,
)

if TYPE_CHECKING:
    from druks.catalog.records import AppRecord, BotRecord, InstructionRecord, WorkflowRecord


async def list_instruction_settings(
    session: AsyncSession,
    app: "AppRecord",
    *,
    settings: InstallationSettings,
    overrides: dict[str, SettingsOverride],
) -> list[InstructionSettingResponse]:
    """The rows of the app's Instructions tab: its instructions, and then its Bot."""
    catalog = await Catalog.current(session)
    declared = [*catalog.instructions_of(app.name)]
    if bot := catalog.get_bot(app.name):
        declared.append(bot)
    return [
        await get_instruction_setting(session, agent, settings=settings, overrides=overrides)
        for agent in declared
    ]


async def get_instruction_setting(
    session: AsyncSession,
    agent: "InstructionRecord | BotRecord",
    *,
    settings: InstallationSettings,
    overrides: dict[str, SettingsOverride],
) -> InstructionSettingResponse:
    harness = await SettingsOverride.agent_harness(
        session, agent.id, settings=settings, overrides=overrides
    )
    model = await SettingsOverride.agent_model(
        session, agent.id, settings=settings, overrides=overrides
    )
    billing = await SettingsOverride.agent_billing(
        session, agent.id, settings=settings, overrides=overrides
    )
    effort = await SettingsOverride.agent_effort(
        session, agent.id, settings=settings, overrides=overrides
    )
    timeout = await SettingsOverride.agent_timeout(
        session, agent.id, agent.timeout, settings=settings, overrides=overrides
    )
    return InstructionSettingResponse(
        name=agent.id,
        label=agent.name or agent.id.rsplit(".", 1)[-1],
        description=agent.description,
        harness=harness.value,
        harness_source=harness.source,
        model=model.value,
        source=model.source,
        billing=billing.value,
        billing_source=billing.source,
        effort=effort.value,
        effort_source=effort.source,
        timeout=timeout.value,
        timeout_source=timeout.source,
    )


async def list_live_choices(model: type[BaseModel]) -> dict[str, list[dict[str, str]]]:
    """The live choices of each field that has any, keyed by field name, after an empty
    choice. Fields that share a source share one call."""
    sources = {
        name: live.source
        for name, field in model.model_fields.items()
        if (live := field_live_choices(field))
    }
    results = {source: await source() for source in set(sources.values())}
    return {
        name: [{"value": "", "label": ""}, *results[source]]
        for name, source in sources.items()
        if results[source]
    }


async def get_workflow_settings(
    session: AsyncSession, workflow: "WorkflowRecord", *, overrides: dict[str, SettingsOverride]
) -> WorkflowSettingsResponse:
    kind = workflow.kind
    fields = [
        SettingsFieldResponse.from_field(
            field,
            value=await SettingsOverride.workflow_setting(
                session, kind, field.name, field.default, overrides=overrides
            ),
            overridden=f"workflow:{kind}:{field.name}" in overrides,
            managed=False,
        )
        for field in workflow.settings
    ]
    if workflow.every:
        # The schedule pair renders like any declared field. The label carries
        # the workflow's name since an app's fields show as one flat list.
        label = kind.rsplit(".", 1)[-1].replace("_", " ")
        fields += [
            SettingsFieldResponse(
                name="schedule",
                label=f"{label} schedule",
                help="How often the scheduled run fires, in the installation timezone.",
                # "cron" is a UI kind like enum/secret: the frontend renders
                # cadence presets with a raw-cron escape hatch.
                type="cron",
                value=await workflow.get_schedule(session, overrides=overrides),
                default=workflow.every,
                choices=None,
                section="",
                visible_when_field="",
                visible_when_values=[],
                secret_set=None,
                overridden=f"workflow:{kind}:schedule" in overrides,
            ),
            SettingsFieldResponse(
                name="schedule_enabled",
                label=f"{label} enabled",
                help="Pause the scheduled run without losing its cadence.",
                type="bool",
                value=await workflow.has_enabled_schedule(session, overrides=overrides),
                default=True,
                choices=None,
                section="",
                visible_when_field="",
                visible_when_values=[],
                secret_set=None,
                overridden=f"workflow:{kind}:schedule_enabled" in overrides,
            ),
        ]
    return WorkflowSettingsResponse(kind=kind, fields=fields)


async def get_app_settings(
    session: AsyncSession,
    app: "AppRecord",
    *,
    settings: InstallationSettings,
    overrides: dict[str, SettingsOverride],
) -> AppSettingsResponse:
    catalog = await Catalog.current(session)
    bot = catalog.get_bot(app.name)
    configured = get_settings().get_configured_settings(app.name)
    values = {
        field.name: await SettingsOverride.app_setting(
            session,
            app.name,
            field.name,
            field.default,
            is_secret=field.is_secret,
            overrides=overrides,
        )
        for field in app.settings
    }
    values.update(configured)
    return AppSettingsResponse(
        name=app.name,
        description=app.description,
        icon=app.icon,
        builtin=app.builtin,
        bot=bot.id if bot else None,
        bot_access=bot.access if bot else None,
        instructions=await list_instruction_settings(
            session, app, settings=settings, overrides=overrides
        ),
        # Surface only the workflows with operator knobs: tunable settings or a
        # schedule to retune.
        workflows=[
            await get_workflow_settings(session, workflow, overrides=overrides)
            for workflow in catalog.workflows.values()
            if workflow.app == app.name and (workflow.settings or workflow.every)
        ],
        settings=[
            SettingsFieldResponse.from_field(
                field,
                value=values[field.name],
                overridden=f"app:{app.name}:{field.name}" in overrides,
                managed=field.name in configured,
            )
            for field in app.settings
        ],
    )
