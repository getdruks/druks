import json

import httpx
from fastapi import HTTPException, status
from fastapi.responses import JSONResponse, Response
from joserfc import jws

from druks.accounts.exceptions import InvalidAssertionError
from druks.accounts.jwt import verify_claims
from druks.redis import get_client
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError
from druks.webhooks import Webhook, WebhookEvent

from .services import MicrosoftTeams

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


class MsteamsMessage(WebhookEvent):
    name = "msteams.message"
    activity: dict


class MsteamsBotJoined(WebhookEvent):
    name = "msteams.bot_joined"
    # A team's General channel has the ID of the team.
    conversation_id: str


class MsteamsMessages(Webhook):
    """Publishes each message that a person of the card's tenant writes in a personal chat
    with the bot or in a team channel, and the bot's join to a team, as facts. It does not
    handle conversations."""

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
        if self.data["type"] == "message":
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

    def keep_service_url(self, card: VaultSecret) -> None:
        """Replies go to the address that the newest activity names, so the card keeps it."""
        if card.identity.get("service_url") != self.data["serviceUrl"]:
            card.identity = {**card.identity, "service_url": self.data["serviceUrl"]}

    async def on_message(self) -> Response:
        """Publish a message with text that a person of the card's tenant wrote in a
        personal chat or a team channel, and one with a file in a personal chat. A person
        has a Microsoft user ID. The bot itself, another bot and a connector have none, so
        their messages are not facts for anyone. Nor is a message of a group chat, of
        another tenant, or of another channel of the Azure Bot."""
        activity = self.data
        card = await MicrosoftTeams.get()
        is_fact = (
            self.is_from_tenant(card)
            and activity["conversation"].get("conversationType") in ("personal", "channel")
            and activity["from"].get("aadObjectId")
            and (activity.get("text") or list_files(activity))
        )
        if is_fact:
            self.keep_service_url(card)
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
            self.keep_service_url(card)
            await MsteamsBotJoined(conversation_id=activity["conversation"]["id"]).publish()
        return JSONResponse({"accepted": True})
