import json
from urllib.parse import quote, unquote, urlsplit

import httpx
from dbos import DBOS
from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response
from joserfc import jws
from microsoft_teams.api.models.adaptive_card import AdaptiveCardActionMessageResponse

from druks import ui
from druks.accounts.exceptions import InvalidAssertionError
from druks.accounts.jwt import verify_claims
from druks.chat.channels.msteams.constants import SHOWN_FIELD_KEY
from druks.chat.channels.msteams.delivery import deliver_notification, get_personal_chat, post
from druks.durable.engine import step_session
from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.notifications import exceptions
from druks.notifications.buttons import decode_click
from druks.notifications.clicks import call_action, check_action, take_choice
from druks.notifications.constants import CLOSED_MESSAGE, INPUT_ID_PREFIX, NOTIFICATION_LOCK
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError
from druks.settings import get_settings
from druks.webhooks import Webhook, WebhookEvent

from .services import SERVICE_URL_KEY, MicrosoftTeams

# Where Microsoft publishes the keys that sign each request to a bot, and its name in the
# tokens: https://login.botframework.com/v1/.well-known/openidconfiguration
KEYS_URL = "https://login.botframework.com/v1/.well-known/keys"
ISSUER = "https://api.botframework.com"
KEYS_KEY = "msteams:keys"
KEYS_TTL_SECONDS = 60 * 60
# The name of Teams among the channels of an Azure Bot.
TEAMS = "msteams"
# The kind of an attachment that is a file that a person uploaded.
FILE_DOWNLOAD_INFO = "application/vnd.microsoft.teams.file.download.info"
# The name of the invoke activity that a click on a button of a card sends.
CARD_ACTION = "adaptiveCard/action"

# What a person reads right after their click.
ANSWERED_MESSAGE = "Druks has your answer."
KEPT_MESSAGE = "Druks keeps your answer until you select Continue."
STARTED_MESSAGE = "Druks runs the action."
NOT_CONNECTED_MESSAGE = (
    "Your Microsoft Teams account is not connected to Druks. The bot tells you in your "
    "personal chat how to connect it."
)
# What a person with no linked account reads in their personal chat after a click on an action.
CONNECT_MESSAGE = (
    "Your Microsoft Teams account is not connected to Druks, so Druks cannot run this action "
    "as you. Connect it here, then click the button again: {url}"
)
# The same message, for an installation with no address for the link.
CONNECT_IN_DRUKS_MESSAGE = (
    "Your Microsoft Teams account is not connected to Druks, so Druks cannot run this action "
    "as you. Open the Microsoft Teams card under Settings → Connections → Services in Druks "
    "and connect it. Then click the button again."
)


async def get_endorsements(key_id: str) -> list[str]:
    """The channels of an Azure Bot that Microsoft lets the signing key ``key_id`` speak
    for. Redis keeps the list of every key for an hour. A key that the kept list does not
    hold is a new one, so Druks reads the list again."""
    kept_keys = await get_client().get(KEYS_KEY)
    endorsements = json.loads(kept_keys) if kept_keys else {}
    if key_id not in endorsements:
        async with httpx.AsyncClient() as http:
            response = await http.get(KEYS_URL)
        response.raise_for_status()
        endorsements = {key["kid"]: key.get("endorsements", []) for key in response.json()["keys"]}
        await get_client().set(KEYS_KEY, json.dumps(endorsements), ex=KEYS_TTL_SECONDS)
    return endorsements.get(key_id, [])


def list_files(activity: dict) -> list[dict]:
    """The files that a person attached to the message ``activity``. Druks takes files from
    a personal chat only, the one place where Microsoft gives a bot files. Other
    attachments, such as the HTML of the text or a pasted picture, are not files."""
    if activity["conversation"]["conversationType"] != "personal":
        return []
    return [
        attachment
        for attachment in activity.get("attachments", [])
        if attachment["contentType"] == FILE_DOWNLOAD_INFO
    ]


def get_values(notification: Notification, position: list[int], data: dict[str, str]) -> dict:
    """The answers to the fields of the clicked block or question, in the shapes that a form's
    fields read. Teams sends each answer as text, and leaves out an empty one."""
    fields, prefix = notification.fields or [], ""
    if position:
        block = notification.blocks[position[0]]
        fields = block.get("fields", [])
        if block["block"] == "form":
            fields = [field.model_dump() for field in ui.Form.model_validate(block).inputs]
        prefix = INPUT_ID_PREFIX.format(position=position[0])
    values = {}
    for field in fields:
        name = prefix + field["name"]
        is_shown = name in data or name == data.get(SHOWN_FIELD_KEY)
        if notification.run_id and not position and not is_shown:
            # Back and Next kept the answer to a question that the card does not show.
            continue
        value = data.get(name, "")
        match field["field"]:
            case "multi_select":
                values[name] = [unquote(option) for option in value.split(",") if option]
            case "checkbox":
                values[name] = value == "true"
            case _:
                values[name] = value
    return values


def get_click_response(text: str) -> JSONResponse:
    """The answer to a click. Teams shows its text only to the person who clicked."""
    return JSONResponse(AdaptiveCardActionMessageResponse(value=text).model_dump(by_alias=True))


class MsteamsMessage(WebhookEvent):
    name = "msteams.message"
    event_label = "Somebody writes a message in Microsoft Teams"
    activity: dict


class MsteamsBotJoined(WebhookEvent):
    name = "msteams.bot_joined"
    event_label = "The bot joins a team in Microsoft Teams"
    # A team's General channel has the ID of the team.
    conversation_id: str


class MsteamsMessages(Webhook):
    """Publishes each message that a person of the card's tenant writes in a personal chat
    with the bot or in a team channel, and the bot's join to a team, as facts. It does not
    handle conversations. A click on a card of the bot answers its notification."""

    provider = MicrosoftTeams.slug
    path = "msteams/messages/"

    async def request_is_authentic(self) -> bool:
        """Whether Microsoft signed the request for the app registration of the card, at
        the address that the body names, with a key that speaks for Teams. An Azure Bot
        has other channels, such as Web Chat, and their keys sign for the same bot."""
        try:
            card = await MicrosoftTeams.get()
        except ServiceNotConnectedError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
        token = self.request.headers.get("authorization", "").removeprefix("Bearer ")
        try:
            claims = await verify_claims(
                token, jwks_url=KEYS_URL, issuer=ISSUER, audience=card.identity["client_id"]
            )
        except InvalidAssertionError as error:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "Microsoft did not sign this request for the app registration of the "
                "Microsoft Teams card. Make sure that the Azure Bot uses the client ID of "
                "the card.",
            ) from error
        key_id = jws.extract_compact(token.encode()).headers()["kid"]
        is_teams_key = TEAMS in await get_endorsements(key_id)
        service_url = claims.get("serviceurl")
        return is_teams_key and bool(service_url) and service_url == self.data.get("serviceUrl")

    def get_delivery_key(self) -> str | None:
        if self.data["type"] in ("message", "conversationUpdate"):
            return f"{self.data['conversation']['id']}:{self.data['id']}"
        return

    def get_action(self) -> str:
        return self.data["type"]

    def is_from_tenant(self, card: VaultSecret) -> bool:
        """Whether Teams sent the activity from the card's tenant."""
        return (
            self.data.get("channelId") == TEAMS
            and self.data.get("channelData", {}).get("tenant", {}).get("id")
            == card.identity["tenant_id"]
        )

    async def keep_service_url(self) -> None:
        """Replies go to the address that the newest activity names, so Redis keeps it."""
        await get_client().set(SERVICE_URL_KEY, self.data["serviceUrl"])

    async def on_invoke(self) -> Response:
        """Answer a click on a button of a card. The edit of the card and the action run after
        the response, because Teams waits for it."""
        activity = self.data
        card = await MicrosoftTeams.get()
        if activity.get("name") != CARD_ACTION or not self.is_from_tenant(card):
            return await self.on_unhandled("invoke")
        try:
            person = activity["from"]
            user, microsoft_id = person["id"], person["aadObjectId"]
            chat_id = activity["conversation"]["id"]
            activity_id = activity["replyToId"]
            action = activity["value"]["action"]
            data = {name: str(value) for name, value in (action.get("data") or {}).items()}
            token, choice, position = decode_click(action["verb"])
        except (KeyError, TypeError, AttributeError, exceptions.MalformedButtonError) as error:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Druks cannot read this button. Click a button of a message that Druks posted.",
            ) from error
        await self.keep_service_url()
        session = card.session
        account_id = await VaultSecret.get_owner_id(
            session,
            authority=MicrosoftTeams.Authentication.get_authority(card.identity["tenant_id"]),
            subject=microsoft_id,
        )
        try:
            notification = await Notification.get_for_token(session, token)
            if not notification:
                raise exceptions.UnknownTokenError()
            values = get_values(notification, position, data)
            if position:
                notification, answers = await check_action(
                    session, token, position, user=user, values=values
                )
                return await self.start_action(
                    notification,
                    position,
                    values=answers,
                    account_id=account_id,
                    user=user,
                    chat_id=chat_id,
                    activity_id=activity_id,
                )
            notification, outcome = await take_choice(
                session,
                token,
                choice,
                user=user,
                account_id=account_id,
                values=values,
                person=person.get("name") or "Someone",
                # The card escapes the whole outcome.
                escape=str,
            )
        except exceptions.StaleRoundError as error:
            # The round ended. The clicked message thus loses its buttons.
            self.log_ignored(event=CARD_ACTION, reason=type(error).__name__)
            await DBOS.start_workflow_async(
                replace_buttons,
                notification.id,
                chat_id=chat_id,
                activity_id=activity_id,
                outcome=CLOSED_MESSAGE,
            )
            return get_click_response(str(error))
        except (exceptions.NotificationError, ObjectNotFound) as error:
            # The question can still be open. The message thus stays.
            self.log_ignored(event=CARD_ACTION, reason=type(error).__name__)
            return get_click_response(str(error))
        await DBOS.start_workflow_async(
            replace_buttons,
            notification.id,
            chat_id=chat_id,
            activity_id=activity_id,
            outcome=outcome,
            # Back and Next name the question to show. They have no outcome.
            question=None if outcome else choice,
        )
        return get_click_response(ANSWERED_MESSAGE if outcome else KEPT_MESSAGE)

    async def start_action(
        self,
        notification: Notification,
        position: list[int],
        *,
        values: dict,
        account_id: str | None,
        user: str,
        chat_id: str,
        activity_id: str,
    ) -> Response:
        """Start the action at ``position`` in the notification's blocks, as the clicker's
        account. A person with no linked account reads in their personal chat how to connect
        one. Nothing then runs."""
        if account_id:
            await DBOS.start_workflow_async(
                run_action,
                notification.id,
                position,
                values=values,
                account_id=account_id,
                user=user,
                chat_id=chat_id,
                activity_id=activity_id,
            )
            return get_click_response(STARTED_MESSAGE)
        reason = CONNECT_IN_DRUKS_MESSAGE
        # The link connects the account, then opens the page of the notification.
        if notification.deep_link:
            page = quote(urlsplit(notification.deep_link).path, safe="")
            endpoint = get_settings().urls.endpoint.rstrip("/")
            reason = CONNECT_MESSAGE.format(
                url=f"{endpoint}/api/oauth/microsoft_teams/connect?next={page}"
            )
        self.log_ignored(event=CARD_ACTION, reason="NoLinkedAccount")
        await DBOS.start_workflow_async(explain_reason, user, reason)
        return get_click_response(NOT_CONNECTED_MESSAGE)

    async def on_message(self) -> Response:
        """Publish a message with text or a file that a person of the card's tenant wrote
        in a personal chat or a team channel. Only a person has a Microsoft user ID: a bot
        and a connector have none."""
        activity = self.data
        card = await MicrosoftTeams.get()
        is_fact = (
            self.is_from_tenant(card)
            and activity["conversation"].get("conversationType") in ("personal", "channel")
            and activity["from"].get("aadObjectId")
            and (activity.get("text") or list_files(activity))
        )
        if is_fact:
            await self.keep_service_url()
            await MsteamsMessage(activity=activity).publish()
        return JSONResponse({"accepted": True})

    async def on_conversationUpdate(self) -> Response:
        """Publish the bot's join to a team of the card's tenant. Other members and other
        changes are not facts for anyone."""
        activity = self.data
        card = await MicrosoftTeams.get()
        is_bot_join = (
            self.is_from_tenant(card)
            and activity["channelData"].get("eventType") == "teamMemberAdded"
            and any(
                member["id"] == activity["recipient"]["id"]
                for member in activity.get("membersAdded", [])
            )
        )
        if is_bot_join:
            await self.keep_service_url()
            await MsteamsBotJoined(conversation_id=activity["conversation"]["id"]).publish()
        return JSONResponse({"accepted": True})


@DBOS.workflow(name="msteams.run_action")
async def run_action(
    notification_id: str,
    position: list[int],
    *,
    values: dict,
    account_id: str,
    user: str,
    chat_id: str,
    activity_id: str,
) -> None:
    """Run the action that a person clicked, then draw its card again, or tell only that
    person why it did not run. DBOS tries only the edit and the reply again."""
    try:
        await call_action(
            notification_id, position, values=values, account_id=account_id, user=user
        )
    except exceptions.ActionRefusedError as error:
        await explain_reason(user, str(error))
    else:
        await replace_buttons(notification_id, chat_id=chat_id, activity_id=activity_id, outcome="")


# DBOS runs a lone step as a workflow of its own. The click handler thus starts these two
# and does not wait for them.
@DBOS.step(name="msteams.replace_buttons", retries_allowed=True, max_attempts=5)
async def replace_buttons(
    notification_id: str,
    *,
    chat_id: str,
    activity_id: str,
    outcome: str,
    question: str | None = None,
) -> None:
    """Replace the buttons of the card with the outcome, or show the selected question of an
    open ask. The lock makes the edit include the result of each action."""
    async with step_session() as session:
        notification = await session.get(Notification, notification_id)
    async with (
        lock(NOTIFICATION_LOCK.format(run=notification.run_id, notification=notification.id)),
        step_session() as session,
    ):
        notification = await session.get(Notification, notification_id)
        if outcome or not notification.is_acknowledged:
            await deliver_notification(
                session,
                notification,
                chat_id,
                activity_id=activity_id,
                outcome=outcome,
                question=question,
            )


@DBOS.step(name="msteams.explain_reason", retries_allowed=True, max_attempts=5)
async def explain_reason(user: str, reason: str) -> None:
    """Tell ``reason`` to the person who clicked, in their personal chat. Nobody else reads
    it there."""
    async with step_session():
        await post(await get_personal_chat(user), reason)
