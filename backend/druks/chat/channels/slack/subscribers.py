from druks.chat.channels.slack.channel import SlackChannel
from druks.db import db_session
from druks.services.slack import Slack
from druks.signals import subscribe


@subscribe("slack.message")
async def route_slack_message(*, message: dict, **_: object) -> None:
    await SlackChannel.route_message(db_session(), await Slack.get(), message)


@subscribe("slack.bot_joined")
async def send_room_welcome(*, room: str, **_: object) -> None:
    client = await Slack.get_client()
    await client.post_markdown(room, await SlackChannel.get_welcome(db_session()))
