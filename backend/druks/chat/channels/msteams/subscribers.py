from druks.chat.channels.msteams.channel import MsteamsChannel
from druks.db import db_session
from druks.services.microsoft_teams import MicrosoftTeams
from druks.signals import subscribe


@subscribe("msteams.message")
async def route_msteams_message(*, activity: dict, **_: object) -> None:
    await MsteamsChannel.route_message(db_session(), await MicrosoftTeams.get(), activity)
