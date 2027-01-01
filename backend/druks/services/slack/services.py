from typing import Any

from pydantic import BaseModel, Field, SecretStr
from slack_sdk.errors import SlackApiError

from druks.services import Service, auth
from druks.services.exceptions import OauthExchangeError
from druks.settings import get_settings

from .client import SLACK_AUTHORITY, SLACK_BOT_SCOPES, SlackClient


class Slack(Service):
    description = "Answers people in Slack."
    docs = "https://docs.druks.ai/services/slack#connect-slack"
    required = False
    # Each method of the Web API is at this host.
    host = "slack.com"

    class Settings(BaseModel):
        signing_secret: SecretStr = Field(title="Signing secret")

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint="https://slack.com/oauth/v2/authorize",
            token_endpoint="https://slack.com/api/oauth.v2.access",
            # Slack issues a person's token only with a scope. This one reads the identity.
            identity_scopes=("users:read",),
            # A fresh sign-in by the same Slack user updates their row.
            identity_key="subject",
            # Druks knows a person by one Slack user of the workspace.
            multiple_accounts=False,
            install_params={"scope": ",".join(SLACK_BOT_SCOPES)},
        )

        @classmethod
        async def complete_install(cls, tokens: dict[str, Any]) -> None:
            cls._check_answer(tokens)
            try:
                bot = await SlackClient(token=tokens["access_token"]).auth_test()
            except SlackApiError as error:
                raise OauthExchangeError(
                    cls.service.slug,
                    "Slack did not accept the new bot token. Install the app again.",
                    context={},
                ) from error
            row = await cls.service.get()
            row.identity = {
                **row.identity,
                "team": bot["team"],
                "team_id": bot["team_id"],
                "bot_name": bot["user"],
                "bot_user_id": bot["user_id"],
            }

        @classmethod
        def get_authority(cls, team_id: str) -> str:
            """Where the people of the workspace ``team_id`` sign in. A Slack user id means
            something only within its workspace."""
            return SLACK_AUTHORITY.format(team_id=team_id)

        @classmethod
        async def get_identity(cls, access_token: str) -> dict[str, Any]:
            """The person behind a user token, keyed the way ``Account.lookup`` finds them."""
            person = await SlackClient(token=access_token).auth_test()
            row = await cls.service.get()
            if person["team_id"] != row.identity.get("team_id"):
                raise OauthExchangeError(
                    cls.service.slug,
                    "the Slack account is in another workspace. Connect your account in the "
                    "workspace that Druks answers in.",
                    context={},
                )
            return {
                "authority": cls.get_authority(person["team_id"]),
                "subject": person["user_id"],
                "name": person["user"],
            }

        @classmethod
        def get_consent_query(cls, scopes: tuple[str, ...]) -> dict[str, str]:
            """Slack takes a person's scopes as ``user_scope``, joined by commas."""
            return {"user_scope": ",".join(scopes)}

        @classmethod
        def read_grant(cls, tokens: dict[str, Any]) -> dict[str, Any]:
            """A person's grant sits under ``authed_user``, with its scopes joined by commas.
            Token rotation stays off, as on every peer, so the access token never expires."""
            cls._check_answer(tokens)
            person = tokens["authed_user"]
            return {
                "access_token": person["access_token"],
                "refresh_token": "",
                "scopes": person["scope"].split(","),
            }

        @classmethod
        def _check_answer(cls, tokens: dict[str, Any]) -> None:
            # Slack answers a refused exchange with HTTP 200 and ``ok`` false.
            if not tokens.get("ok"):
                raise OauthExchangeError(
                    cls.service.slug,
                    f"Slack answered {tokens.get('error')}. Try again.",
                    context={},
                )

    @classmethod
    async def get_bot_token(cls) -> str:
        """The bot token the install granted."""
        return await cls.get_access_token()

    @classmethod
    async def get_client(cls) -> SlackClient:
        return SlackClient(token=await cls.get_bot_token())

    @classmethod
    def get_create_url(cls) -> str:
        return f"/api/apps/core/services/{cls.slug}/manifest"

    @classmethod
    def get_manifest(cls) -> dict[str, Any]:
        urls = get_settings().urls
        return {
            "display_information": {
                "name": "Druks",
                "description": "Your Druks agent, in Slack.",
            },
            "features": {
                "bot_user": {"display_name": "Druks", "always_online": True},
                # Without a writable Messages tab, Slack refuses every DM to the bot.
                "app_home": {"messages_tab_enabled": True, "messages_tab_read_only_enabled": False},
            },
            "oauth_config": {
                "redirect_urls": [f"{urls.endpoint.rstrip('/')}/api/oauth/callback"],
                "scopes": {"bot": list(SLACK_BOT_SCOPES), "user": list(cls.scopes())},
            },
            "settings": {
                "event_subscriptions": {
                    "request_url": f"{urls.webhook_base}/_external/slack/events/",
                    "bot_events": [
                        "member_joined_channel",
                        "message.channels",
                        "message.groups",
                        "message.im",
                        "message.mpim",
                    ],
                },
                "interactivity": {
                    "is_enabled": True,
                    "request_url": f"{urls.webhook_base}/_external/slack/interactivity/",
                },
                "token_rotation_enabled": False,
            },
        }
