from datetime import UTC, datetime

from druks import ui
from druks.accounts import Account
from druks.browser.models import BrowserPermission, BrowserProfile
from druks.catalog import Catalog
from druks.db import db_session
from druks.exceptions import ObjectNotFound
from druks.harnesses import providers
from druks.harnesses.config import get_agent_execution, has_credential
from druks.registry import app_registry, service_registry
from druks.user_settings.models import InstallationSettings, SettingsOverride

from .constants import BOT_NAME
from .models import Conversation, Message
from .service import get_browser_card

# What the card calls a subscription at each provider.
PLANS = {providers.AnthropicProvider.id: "Claude", providers.OpenAiProvider.id: "ChatGPT"}
# The route that starts a Claude sign-in and opens claude.ai.
CLAUDE_SIGN_IN_URL = "/api/apps/chat/onboarding/model/sign-ins/anthropic"
SERVICES_SETTINGS_URL = "/settings/connections?service={slug}"


@ui.page("/model")
async def model_card():
    """The model card of Set up Druks. It says Connected when the Chat Bot, the agent of
    Set up Druks, has a credential for the person, on their subscription when they chose
    one. Else it offers each connect that gives one. While only the welcome is there, the
    first person gets Continue, and a teammate chooses what their own chats run on: the
    team's key or a subscription of their own."""
    session = db_session()
    account = await Account.get_current(session)
    settings = await InstallationSettings.get_or_create(session)
    bot = (await Catalog.current(session)).get_bot("chat")
    _, model, billing = await get_agent_execution(
        session,
        bot.id,
        account.id,
        settings=settings,
        subscription_provider=account.chat_subscription,
    )
    provider_id = model.partition("/")[0]
    onboarding = await Conversation.get_onboarding(session, account.id)
    is_welcome_only = bool(onboarding and onboarding.message_count == 1)
    if (account.is_default or not is_welcome_only) and await has_credential(
        session, model, billing, account_id=account.id
    ):
        if billing == "subscription":
            name = f"Your {PLANS[provider_id]} plan"
        else:
            label = await providers.provider_label(session, provider_id)
            name = f"Your team's {label} key"
        controls = []
        # Only the welcome is there: the credential came from outside the card, so no
        # connect started the agent's first turn.
        if is_welcome_only:
            controls = [
                ui.Action(label="Continue", operation="continue_onboarding", tone="primary")
            ]
        return _get_card(
            account,
            ui.Callout(
                f"{name} is connected.", tone="success", title="Connected", controls=controls
            ),
        )
    sign_in_cards = {
        providers.AnthropicProvider.id: _get_claude_card,
        providers.OpenAiProvider.id: _get_chatgpt_card,
    }
    # An admin's connect sets the shared defaults while they run on no credential, so that
    # admin chooses. A teammate chooses a subscription of their own, and the first person
    # connects what the Chat Bot runs on.
    is_admin_choice = account.is_admin and not await has_credential(
        session, settings.default_model, settings.default_billing
    )
    if not account.is_default:
        choices = []
        _, team_model, team_billing = await get_agent_execution(
            session, bot.id, account.id, settings=settings
        )
        if team_billing == "api_key" and await has_credential(session, team_model, team_billing):
            label = await providers.provider_label(session, team_model.partition("/")[0])
            choices.append(
                _get_choice(f"Your team's {label} key", "Shared by the team. Ready now.", None)
            )
        for subscription_provider in PLANS:
            _, subscription_model, subscription_billing = await get_agent_execution(
                session,
                bot.id,
                account.id,
                settings=settings,
                subscription_provider=subscription_provider,
            )
            name = f"Your {PLANS[subscription_provider]} plan"
            if await has_credential(
                session, subscription_model, subscription_billing, account_id=account.id
            ):
                choices.append(_get_choice(name, "Ready now.", subscription_provider))
            else:
                choices.append(await sign_in_cards[subscription_provider](account.id, name))
        if is_admin_choice:
            choices.append(_get_key_card())
        return _get_card(account, ui.Cards(cards=choices, layout="stack"))
    if is_admin_choice:
        cards = [
            await get_card(account.id, PLANS[card_provider_id])
            for card_provider_id, get_card in sign_in_cards.items()
        ]
        return _get_card(account, ui.Cards(cards=[*cards, _get_key_card()], layout="stack"))
    if billing == "subscription":
        return _get_card(
            account,
            ui.Cards(
                title=f"Your team runs on {PLANS[provider_id]}",
                cards=[await sign_in_cards[provider_id](account.id, PLANS[provider_id])],
                layout="stack",
            ),
        )
    label = await providers.provider_label(session, provider_id)
    return _get_card(
        account,
        ui.Callout(
            f"The agents of your team run on a {label} key, and your team has none. An admin "
            "adds the key in Settings → Providers.",
            tone="warning",
            title="No model yet",
        ),
    )


@ui.page("/tools/{message_id}")
async def tools_card(message_id: str):
    session = db_session()
    account = await Account.get_current(session)
    message = await session.get(Message, message_id)
    conversation = None
    if message and message.task_services:
        conversation = await Conversation.get_for_account(session, message.conversation_id, account)
    if not conversation:
        raise ObjectNotFound("message", {"id": message_id})
    # druks.toml can switch a service off after a reply showed its card.
    task_services = [
        task_service
        for task_service in message.task_services
        if task_service.slug in service_registry
    ]
    rows = []
    can_continue = True
    for task_service in sorted(task_services, key=lambda entry: not entry.is_required):
        service = service_registry.get(task_service.slug)
        is_connected = await service.is_connected()
        if is_connected:
            state = ui.StatusValue("Connected", tone="success")
        elif account.is_admin:
            state = ui.ControlsValue(
                [
                    ui.Link(
                        "Connect",
                        # Only a manifest brings the new app's credentials back to Druks.
                        url=await service.get_install_url()
                        or (service.get_create_url() if service.manifest else "")
                        or SERVICES_SETTINGS_URL.format(slug=service.slug),
                    )
                ]
            )
        else:
            state = ui.TextValue("An admin connects it.")
        if task_service.is_required and not is_connected:
            can_continue = False
        rows.append(
            ui.TableRow([ui.TextValue(service.title, description=task_service.purpose), state])
        )
        # The installation's connection is not the person's own sign-in, which each
        # person makes for themselves through the client that the service's row names. A
        # service connected with an API key alone has no client.
        if (
            is_connected
            and service.Authentication.has_sign_in()
            and "client_id" in (await service.get()).identity
        ):
            if await service.list_for_account(account):
                sign_in = ui.StatusValue("Connected", tone="success")
            else:
                sign_in = ui.ControlsValue(
                    [ui.Link("Connect your account", url=f"/api/oauth/{service.slug}/connect")]
                )
            rows.append(ui.TableRow([ui.TextValue(f"Your {service.title} account"), sign_in]))
    for task_setting in message.task_settings:
        app = app_registry.get(task_setting.app)
        model = app and app.settings_model
        # The card also shows a call that Druks refused, and druks.toml can switch the
        # app off after a reply showed its card.
        if model and task_setting.field in model.model_fields:
            # The settings also hold a default, which nobody saved.
            is_saved = (
                await SettingsOverride.app_setting(
                    session, app.name, task_setting.field, None, is_secret=False
                )
                == task_setting.value
            )
            if is_saved:
                state = ui.StatusValue("Saved", tone="success")
            elif account.is_admin:
                state = ui.ControlsValue(
                    [
                        ui.Action(
                            label="Save",
                            operation="save_task_setting",
                            arguments={
                                "message_id": message.id,
                                "app": task_setting.app,
                                "field": task_setting.field,
                            },
                        )
                    ]
                )
            else:
                state = ui.TextValue("An admin saves it.")
            if not is_saved:
                can_continue = False
            title = model.model_fields[task_setting.field].title or task_setting.field
            rows.append(
                ui.TableRow(
                    [
                        ui.TextValue(
                            f"{title}: {task_setting.value}",
                            description=f"A setting of {app.title}.",
                        ),
                        state,
                    ]
                )
            )
    controls = []
    if await conversation.get_newest_message_id(session) == message.id:
        controls = [
            ui.Action(
                label="Skip the rest",
                operation="create_message",
                arguments={"conversation_id": conversation.id, "body": "Skip the rest"},
            )
        ]
        if can_continue:
            controls.append(
                ui.Action(
                    label="Continue",
                    operation="create_message",
                    arguments={"conversation_id": conversation.id, "body": "Continue"},
                    tone="primary",
                )
            )
    return ui.Page(
        "Connect your tools",
        blocks=[
            ui.Card(
                title="Connect your tools",
                description="Connect what your first job needs now. Add the rest any time.",
                blocks=[
                    ui.Table(
                        columns=[ui.TableColumn("Tool"), ui.TableColumn("Status", align="end")],
                        rows=rows,
                    )
                ],
                controls=controls,
            )
        ],
    )


@ui.page("/browser/{message_id}")
async def browser_card(message_id: str):
    """The browser card of a reply. It asks the person to allow the agent of the chat on
    the profile for the site of the agent's last page, or to sign in to it. It reads the
    profile each time the web chat draws it."""
    session = db_session()
    account = await Account.get_current(session)
    conversation, message = await get_browser_card(session, message_id, account)
    name = conversation.agent.name if conversation.agent else BOT_NAME
    host = message.browser_host
    profile = await BrowserProfile.lookup(session, account=account, host=host)
    site = profile.site if profile else BrowserProfile.get_site(host)
    is_ready = bool(profile and profile.is_ready)
    # The person signs in to a profile of their own, so only a shared profile that is
    # ready is not theirs.
    whose = "the shared" if is_ready and profile.is_shared else "your"
    text = f"{name} wants to use {whose} browser profile for {site} in this chat."
    controls = []
    if is_ready and await BrowserPermission.exists(
        session, conversation_id=conversation.id, profile_id=profile.id
    ):
        text = f"{name} can use {whose} browser profile for {site} in this chat."
    # The agent can turn private after its reply.
    elif conversation.agent and not conversation.agent.is_visible_to(account):
        text = f"You can no longer talk to {name}, so it does not get a browser profile for {site}."
    elif await conversation.get_newest_message_id(session) == message.id:
        controls = [
            ui.Action(
                label="Not now",
                operation="create_message",
                arguments={"conversation_id": conversation.id, "body": "Not now"},
            ),
            ui.Action(
                label="Allow" if is_ready else "Sign in",
                operation="answer_browser_card",
                arguments={"message_id": message.id},
                tone="primary",
            ),
        ]
    return ui.Page(
        "Browser profile",
        blocks=[ui.Card(title="Browser profile", description=text, controls=controls)],
    )


async def _get_claude_card(account_id: str, title: str) -> ui.Card:
    """The Claude card, in the state of the person's sign-in. It is called ``title`` while
    no sign-in waits."""
    sign_in = await providers.AnthropicProvider.get_sign_in(account_id)
    if providers.AnthropicProvider().sign_in == "token":
        return ui.Card(
            title=title,
            description="Claude Pro or Max plan. Runs Claude Code.",
            controls=[
                ui.Action(
                    label="Paste a setup token",
                    operation="paste_claude_token",
                    tone="primary",
                    fields=[
                        ui.SecretField(
                            name="token",
                            label="Setup token",
                            help_text="Run claude setup-token, and paste the token that it prints.",
                            is_required=True,
                        )
                    ],
                )
            ],
        )
    if _is_waiting(sign_in):
        return ui.Card(
            title="Sign in with Claude",
            description="Approve Druks in the claude.ai window. claude.ai then shows a code. "
            "Paste the code here.",
            blocks=[
                ui.Text("Waiting for your approval on claude.ai…"),
                ui.Form(
                    fields=[
                        ui.TextField(
                            name="code",
                            label="Code",
                            placeholder="Paste the code from claude.ai",
                            is_required=True,
                        )
                    ],
                    action=ui.Action(
                        label="Connect", operation="finish_claude_sign_in", tone="primary"
                    ),
                    extra_actions=[
                        ui.Action(
                            label="Cancel",
                            operation="cancel_sign_in",
                            arguments={"provider_id": providers.AnthropicProvider.id},
                        )
                    ],
                ),
            ],
        )
    return ui.Card(
        title=title,
        description="Claude Pro or Max plan. Runs Claude Code.",
        blocks=_get_ending(sign_in),
        controls=[ui.Link("Sign in with Claude", url=CLAUDE_SIGN_IN_URL)],
    )


async def _get_chatgpt_card(account_id: str, title: str) -> ui.Card:
    """The ChatGPT card, in the state of the person's sign-in. It is called ``title`` while
    no sign-in waits."""
    sign_in = await providers.OpenAiProvider.get_sign_in(account_id)
    if _is_waiting(sign_in):
        return ui.Card(
            title="Sign in with ChatGPT",
            description="Enter the code on the OpenAI page, and approve Druks. This "
            "conversation goes on by itself.",
            blocks=[
                ui.Callout(
                    "In ChatGPT, open Settings → Security, and turn on device code "
                    "authorization for Codex. In a managed workspace, an admin turns it on.",
                    title="Before you enter the code",
                ),
                ui.Facts([ui.Fact("Code", sign_in["code"])]),
                ui.Text("Waiting for your approval on OpenAI…"),
            ],
            controls=[
                ui.Action(
                    label="Cancel",
                    operation="cancel_sign_in",
                    arguments={"provider_id": providers.OpenAiProvider.id},
                ),
                ui.Link("Open OpenAI", url=sign_in["page"]),
            ],
        )
    return ui.Card(
        title=title,
        description="ChatGPT Plus or Pro plan. Runs Codex.",
        blocks=_get_ending(sign_in),
        controls=[
            ui.Action(
                label="Sign in with ChatGPT", operation="sign_in_with_chatgpt", tone="primary"
            )
        ],
    )


def _get_choice(title: str, description: str, chat_subscription: str | None) -> ui.Card:
    """A choice that the teammate can use now, with no sign-in: a subscription of theirs,
    or the team's key for None. Use this makes it what their own chats run on, and starts
    the agent's first turn."""
    return ui.Card(
        title=title,
        description=description,
        controls=[
            ui.Action(
                label="Use this",
                operation="continue_onboarding",
                arguments={"chat_subscription": chat_subscription},
                tone="primary",
            )
        ],
    )


def _get_key_card() -> ui.Card:
    """The card where an admin adds a key, which belongs to the installation."""
    return ui.Card(
        title="An API key",
        description="An Anthropic or OpenAI key. Druks checks the key before it stores it.",
        controls=[
            ui.Action(
                label="Add a key",
                operation="add_model_key",
                fields=[
                    ui.SelectField(
                        name="provider",
                        label="Provider",
                        options=[
                            ui.Option(provider.label, value=provider.id)
                            for provider in (providers.AnthropicProvider, providers.OpenAiProvider)
                        ],
                        is_required=True,
                    ),
                    ui.SecretField(name="key", label="API key", is_required=True),
                ],
            )
        ],
    )


def _get_card(account: Account, block: ui.Block) -> ui.Page:
    """The model card, around ``block``."""
    if account.is_default:
        title = "Connect a model"
        description = (
            "Your agents run on the model that you connect here. You can add more later in "
            "Settings → Providers."
        )
    else:
        title = "Choose a model"
        description = "Use the team's model, or connect your own plan."
    return ui.Page(title, blocks=[ui.Card(title=title, description=description, blocks=[block])])


def _is_waiting(sign_in: dict | None) -> bool:
    """Whether the person's sign-in waits for their approval: it has not failed, and its
    flow has not expired."""
    if sign_in:
        deadline = datetime.fromisoformat(sign_in["deadline"])
        return not sign_in["failure"] and deadline > datetime.now(UTC)
    return False


def _get_ending(sign_in: dict | None) -> list[ui.Block]:
    """Why the person's last sign-in ended: it failed, or it expired."""
    if sign_in and sign_in["failure"]:
        return [ui.Callout(sign_in["failure"], tone="danger", title="The sign-in failed")]
    if sign_in:
        return [ui.Callout("The sign-in expired. Sign in again.", tone="warning")]
    return []
