import logging
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

import druks.settings
from druks.accounts.dependencies import current_account, current_admin_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.chat.bridge import Bridge
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.models import Reminder
from druks.durable.engine import apply_schedules
from druks.exceptions import ObjectNotFound
from druks.harnesses.base import Harness
from druks.harnesses.config import check_agent_configs
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.harnesses.providers import get_provider
from druks.harnesses.registry import get_harnesses
from druks.models import Base
from druks.registry import (
    channel_registry,
    get_app,
    get_bot,
    get_instruction,
    get_workflow,
    iter_apps,
)
from druks.sandbox.client import sandbox_client
from druks.sandbox.datastructures import Sandbox
from druks.sandbox.exceptions import TemplateNotFound, TemplateUnavailable
from druks.schedules.models import Schedule
from druks.schedules.service import apply_schedule
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.teams.dependencies import require_named_app_access
from druks.workflows import Instruction, Workflow

from . import reads
from .datastructures import ALLOWED_EFFORTS
from .models import InstallationSettings, SettingsOverride
from .schemas import (
    AppsSettingsResponse,
    AppsSettingsUpdate,
    HarnessResponse,
    PersonalSettingsResponse,
    SandboxTemplateResponse,
    SettingsResponse,
    UpdatePersonalSettingsRequest,
    UpdateSettingsRequest,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])

_EXECUTION_DEFAULTS = (
    "default_harness",
    "default_model",
    "default_billing",
    "default_effort",
    "fast_mode",
    "default_timeout",
)

Box = Literal["agent", "chat"]
_DRUKBOX_DOWN = "Drukbox did not answer. Try again later."

logger = logging.getLogger(__name__)


@router.get("/harnesses", response_model=list[HarnessResponse], response_model_by_alias=True)
async def list_harnesses() -> tuple[type[Harness], ...]:
    return get_harnesses()


@router.get("", response_model=SettingsResponse, response_model_by_alias=True)
async def get_settings(session: SessionDep) -> SettingsResponse:
    settings = await InstallationSettings.get_or_create(session)
    return SettingsResponse.from_settings(settings, druks.settings.get_settings().sandbox)


@router.get("/personal", response_model=PersonalSettingsResponse, response_model_by_alias=True)
async def get_personal_settings(
    account: Account = Depends(current_account),
) -> Account:
    return account


@router.patch(
    "",
    response_model=SettingsResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def update_settings(session: SessionDep, body: UpdateSettingsRequest) -> SettingsResponse:
    fields = body.model_dump(exclude_unset=True, exclude_none=True)
    sandbox = druks.settings.get_settings().sandbox
    for box in ("agent", "chat"):
        if f"{box}_machine" in fields:
            machine = fields[f"{box}_machine"]
            if pin := sandbox.pins.get(box):
                raise HTTPException(
                    status_code=422,
                    detail=f"Configuration sets the {box} box machine to {pin!r}. Change the pin "
                    "in [sandbox.pins] of druks.toml.",
                )
            if machine and machine not in sandbox.machines:
                raise HTTPException(
                    status_code=422,
                    detail=f"Druks has no machine {machine!r}. Select one that "
                    "[sandbox.machines] of druks.toml declares.",
                )
    settings = await InstallationSettings.get_or_create(session)
    if fields:
        await settings.update(**fields)
        if any(field in fields for field in _EXECUTION_DEFAULTS):
            await check_agent_configs(session, settings)
        if "default_model" in fields or "default_billing" in fields:
            await Instruction.wake_runs_waiting_for_quota(session)
    return SettingsResponse.from_settings(settings, sandbox)


def _list_box_sandboxes() -> dict[str, tuple[Box, Sandbox]]:
    """Each sandbox that runs on the agent box or on Chat's box, by its label."""
    agent = [
        Workflow.sandbox,
        *(workflow.sandbox for app in iter_apps() for workflow in app.workflows.all()),
    ]
    sandboxes: dict[str, tuple[Box, Sandbox]] = {
        f"{sandbox.module}:{sandbox.setup}": ("agent", sandbox) for sandbox in agent
    }
    sandboxes[f"{Bridge.sandbox.module}:{Bridge.sandbox.setup}"] = ("chat", Bridge.sandbox)
    return sandboxes


async def _get_machine_choices(session: AsyncSession) -> dict[Box, str]:
    installation = await InstallationSettings.get_or_create(session)
    choices = {"agent": installation.agent_machine, "chat": installation.chat_machine}
    # Drukbox can take a while to answer. The session holds no connection meanwhile.
    await session.commit()
    return choices


@router.get(
    "/templates",
    response_model=list[SandboxTemplateResponse],
    response_model_by_alias=True,
    # The states name the sandboxes of every app and carry the errors of their builds.
    dependencies=[Depends(current_admin_account)],
)
async def list_templates(session: SessionDep) -> list[SandboxTemplateResponse]:
    """The template of each sandbox of the agent box and of Chat's box, on the provider of
    the box's machine."""
    choices = await _get_machine_choices(session)
    templates = []
    try:
        listed = await sandbox_client.list_templates()
        for label, (box, sandbox) in _list_box_sandboxes().items():
            provider = sandbox.get_machine(box, choice=choices[box]).provider
            try:
                template = await sandbox_client.get_template(
                    provider=provider,
                    base_image=sandbox.get_base_image(provider),
                    setup_script_hash=sandbox.setup_script_hash,
                    templates=listed,
                )
            except TemplateNotFound:
                templates.append(
                    SandboxTemplateResponse(
                        box=box, label=label, provider=provider, status="missing"
                    )
                )
            else:
                templates.append(
                    SandboxTemplateResponse(
                        box=box,
                        label=label,
                        provider=template.provider,
                        status=template.status,
                        error=template.last_error,
                    )
                )
    except HarnessSandboxProvisioningError as error:
        logger.warning("Drukbox did not answer for sandbox templates: %s", error)
        raise HTTPException(status_code=503, detail=_DRUKBOX_DOWN) from error
    return templates


@router.post(
    "/templates",
    response_model=SandboxTemplateResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def build_sandbox_template(
    session: SessionDep, label: str = Body(..., embed=True)
) -> SandboxTemplateResponse:
    """Start the build of the template that ``label`` names. Drukbox builds a failed
    template again. The request does not wait for the build. The page reads the template
    again until the build ends."""
    sandboxes = _list_box_sandboxes()
    if label not in sandboxes:
        raise ObjectNotFound("sandbox", {"label": label})
    box, sandbox = sandboxes[label]
    choices = await _get_machine_choices(session)
    try:
        template = await sandbox.build(label=label, box=box, choice=choices[box], until_built=False)
    except HarnessSandboxProvisioningError as error:
        logger.warning("Drukbox did not answer for sandbox templates: %s", error)
        raise HTTPException(status_code=503, detail=_DRUKBOX_DOWN) from error
    except TemplateUnavailable as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return SandboxTemplateResponse(
        box=box,
        label=label,
        provider=template.provider,
        status=template.status,
        error=template.last_error,
    )


@router.patch("/personal", response_model=PersonalSettingsResponse, response_model_by_alias=True)
async def update_personal_settings(
    session: SessionDep,
    body: UpdatePersonalSettingsRequest,
    account: Account = Depends(current_account),
) -> Account:
    fields = body.model_dump(exclude_unset=True, exclude_none=True)
    if "notification_channel_id" in body.model_fields_set:
        channel_id = body.notification_channel_id
        if channel_id and channel_id not in [
            channel["id"] for channel in await SlackChannel.list_rooms(account=account)
        ]:
            raise HTTPException(
                status_code=422,
                detail=f"The bot is not in {channel_id}, or you are not in this private "
                "channel. Choose a channel from the list.",
            )
        fields["notification_channel_id"] = channel_id or None
    if "chat_subscription" in body.model_fields_set:
        if body.chat_subscription and not await VaultSecret.list_subscriptions(
            session, Audience.provider(body.chat_subscription), account_id=account.id
        ):
            raise HTTPException(
                status_code=422,
                detail=f"Connect your {get_provider(body.chat_subscription).label} subscription in "
                "Settings → Providers first.",
            )
        fields["chat_subscription"] = body.chat_subscription
    if fields:
        await account.update_preferences(**fields)
    if "timezone" in fields:
        # Move the account's schedules to the new timezone immediately, not at the next launch.
        # The row locks make a delete wait until the new timezone is applied.
        for schedule in await Schedule.list_for_account(session, account.id, for_update=True):
            await apply_schedule(schedule)
        # A reminder holds its next time, which the old timezone gave.
        for reminder in await Reminder.list_for_account(session, account.id):
            if reminder.cron:
                reminder.next_send_at = reminder.get_next_send_at(Base.utc_now())
    return account


@router.get("/apps", response_model=AppsSettingsResponse, response_model_by_alias=True)
async def get_app_settings(
    session: SessionDep, account: Account = Depends(current_account)
) -> AppsSettingsResponse:
    settings = await InstallationSettings.get_or_create(session)
    overrides = await SettingsOverride.list_by_key(session)
    projected = [
        await reads.get_app_settings(session, app, settings=settings, overrides=overrides)
        for app in await account.list_usable_apps()
    ]
    return AppsSettingsResponse(
        allowed_efforts=list(ALLOWED_EFFORTS),
        apps=[app for app in projected if app.instructions or app.workflows or app.settings],
        channels=[
            channel.name
            for channel in channel_registry.all()
            if await channel.service.is_connected()
        ],
    )


@router.get("/apps/choices", dependencies=[Depends(require_named_app_access)])
async def get_app_setting_choices(app: str) -> dict[str, list[dict[str, str]]]:
    """The live choices of an app's settings. The settings page asks for them when it
    opens the app."""
    settings_model = get_app(app).settings_model
    return await reads.list_live_choices(settings_model) if settings_model else {}


@router.patch(
    "/apps",
    response_model=AppsSettingsResponse,
    response_model_by_alias=True,
)
async def update_app_settings(
    session: SessionDep,
    body: AppsSettingsUpdate,
    account: Account = Depends(current_admin_account),
) -> AppsSettingsResponse:
    for name, harness in body.instruction_harnesses.items():
        await SettingsOverride.set_agent_harness(session, name, harness)
    for name, model in body.instruction_models.items():
        await SettingsOverride.set_agent_model(session, name, model)
    for name, billing in body.instruction_billings.items():
        await SettingsOverride.set_agent_billing(session, name, billing)
    # A cell set alone must still fit the two that it inherits. The check thus reads the
    # stored triple. A rejection rolls the writes back.
    for name in {*body.instruction_harnesses, *body.instruction_models, *body.instruction_billings}:
        if not get_instruction(name) and not get_bot(name):
            raise HTTPException(
                status_code=422,
                detail=f"Druks has no instruction or bot {name!r}. Select one that an installed "
                "app declares.",
            )
    if body.instruction_harnesses or body.instruction_models or body.instruction_billings:
        installation = await InstallationSettings.get_or_create(session)
        await check_agent_configs(session, installation)

    for name, effort in body.instruction_efforts.items():
        await SettingsOverride.set_agent_effort(session, name, effort)

    for name, timeout in body.instruction_timeouts.items():
        await SettingsOverride.set_agent_timeout(session, name, timeout)

    changed_apps = []
    try:
        for kind, changes in body.workflow_settings.items():
            workflow = get_workflow(kind)
            if not workflow:
                raise HTTPException(
                    status_code=422,
                    detail=f"Druks has no workflow {kind!r}. Select one that an installed app "
                    "declares.",
                )
            for field, value in changes.items():
                await workflow.override_setting(field, value)
        for app_name, changes in body.app_settings.items():
            try:
                app = get_app(app_name)
            except KeyError as error:
                raise HTTPException(
                    status_code=422,
                    detail=f"Druks has no app {app_name!r}. Select an installed app.",
                ) from error
            for field, value in changes.items():
                await app.override_setting(field, value)
            changed_apps.append(app)
        settings_problems = {}
        for app in changed_apps:
            if problems := (await app.settings()).clean():
                settings_problems[app.name] = problems
    except ValueError as error:
        # Druks answers 422 for a domain rejection. override_setting and App.settings() redact each
        # value that they refuse. No secret thus gets into the message.
        raise HTTPException(status_code=422, detail=str(error)) from error

    if settings_problems:
        raise HTTPException(status_code=422, detail=settings_problems)

    if any(
        "schedule" in changes or "schedule_enabled" in changes
        for changes in body.workflow_settings.values()
    ):
        # Update the DBOS crons immediately, not at the next launch. The reconciler reads the
        # overrides that the session of this request wrote.
        await apply_schedules(session)

    if body.instruction_models or body.instruction_billings:
        await Instruction.wake_runs_waiting_for_quota(session)

    return await get_app_settings(session, account)
