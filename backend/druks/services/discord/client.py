import json
from collections.abc import Sequence
from importlib.metadata import version
from urllib.parse import quote

import httpx

from .exceptions import DiscordError

# Discord asks each client for a User-Agent of this form, and can block a request without it.
USER_AGENT = f"DiscordBot (https://druks.ai, {version('druks')})"
# Without allowed_mentions, Discord notifies each user, role and @everyone that the text names.
NO_MENTIONS = {"parse": []}


class DiscordClient:
    """Discord's HTTP API, as one bot. Each call sends Discord's JSON as it is, and returns
    Discord's answer. A message that names no ``allowed_mentions`` notifies no one."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/v10"
        self.headers = {"Authorization": f"Bot {api_key}", "User-Agent": USER_AGENT}

    async def request(self, method: str, path: str, **values):
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            reason = json.dumps(response.json())
        except ValueError:
            # Cloudflare in front of Discord answers some failures with no JSON.
            reason = response.reason_phrase
        raise DiscordError(
            f"Discord answered {method} {self.url}{path} with HTTP {response.status_code}: {reason}"
        )

    async def list_messages(self, channel_id: str, params: dict | None = None) -> list[dict]:
        """At most 100 messages of the channel ``channel_id``, the newest first:
        ``GET /channels/{channel_id}/messages``. ``params`` holds Discord's ``limit``, 50 when
        it is absent, and one of ``before``, ``after`` and ``around``, each the id of a message.
        Discord gives no cursor: the page before this one is ``before`` its oldest message."""
        return await self.request(
            "GET", f"/channels/{quote(channel_id, safe='')}/messages", params=params or {}
        )

    async def create_message(
        self, channel_id: str, body: dict, *, files: Sequence[tuple[str, bytes]] = ()
    ) -> dict:
        """Post the message ``body`` in the channel ``channel_id``, with each file of ``files``
        as its name and its bytes, and return the message:
        ``POST /channels/{channel_id}/messages``. A ``message_reference`` in ``body`` makes
        the message a reply. A create that runs again posts the message again, unless ``body``
        holds a ``nonce`` with ``enforce_nonce``, which Discord checks for a few minutes."""
        path = f"/channels/{quote(channel_id, safe='')}/messages"
        message = {"allowed_mentions": NO_MENTIONS, **body}
        if files:
            # Discord reads the JSON of a message with files from the form field payload_json.
            return await self.request(
                "POST",
                path,
                data={"payload_json": json.dumps(message)},
                files=[(f"files[{number}]", file) for number, file in enumerate(files)],
            )
        return await self.request("POST", path, json=message)

    async def edit_message(self, channel_id: str, message_id: str, body: dict) -> dict:
        """Put ``body`` in the message ``message_id`` that the bot posted in the channel
        ``channel_id``, and return the message:
        ``PATCH /channels/{channel_id}/messages/{message_id}``. Discord parses the mentions of
        an edit again, so an edit too notifies no one unless ``body`` names its
        ``allowed_mentions``."""
        return await self.request(
            "PATCH",
            f"/channels/{quote(channel_id, safe='')}/messages/{quote(message_id, safe='')}",
            json={"allowed_mentions": NO_MENTIONS, **body},
        )
