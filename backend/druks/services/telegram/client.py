import json
from collections.abc import Sequence
from urllib.parse import quote

import httpx

from druks.settings import get_settings

from .exceptions import TelegramError


class TelegramClient:
    """The Bot API of Telegram, as one bot. Each call sends Telegram's parameters as they
    are, and returns the ``result`` of Telegram's answer. ``params`` holds the other
    parameters of a method, such as ``{"parse_mode": "HTML"}``. Telegram takes the token of
    the bot in the path of each request, so no error of the client quotes the URL."""

    def __init__(self, api_key: str, webhook_secret: str) -> None:
        self.url = f"https://api.telegram.org/bot{quote(api_key, safe=':')}"
        self.webhook_secret = webhook_secret

    async def request(self, method: str, **values):
        """The ``result`` of the Bot API method ``method``, such as ``sendMessage``."""
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) as http:
                response = await http.post(f"{self.url}/{method}", **values)
        except httpx.HTTPError as error:
            # httpx keeps the request on its error, and the URL of the request holds the token.
            raise TelegramError(
                f"Druks could not reach Telegram for {method}: {type(error).__name__}"
            ) from None
        if response.is_success:
            return response.json()["result"]
        try:
            description = response.json()["description"]
        except (ValueError, KeyError):
            # A proxy in front of Telegram answers some failures with no JSON.
            description = response.reason_phrase
        raise TelegramError(
            f"Telegram answered {method} with HTTP {response.status_code}: {description}"
        )

    async def get_me(self) -> dict:
        return await self.request("getMe")

    async def send_message(self, chat_id: int | str, text: str, params: dict | None = None) -> dict:
        """Send ``text`` to the chat ``chat_id``, and return the message. A send that runs
        again sends the text again."""
        return await self.request(
            "sendMessage", json={**(params or {}), "chat_id": chat_id, "text": text}
        )

    async def edit_message_text(
        self, chat_id: int | str, message_id: int, text: str, params: dict | None = None
    ) -> dict:
        """Put ``text`` in the message ``message_id`` of the chat ``chat_id``, and return
        the message."""
        return await self.request(
            "editMessageText",
            json={**(params or {}), "chat_id": chat_id, "message_id": message_id, "text": text},
        )

    async def send_document(
        self, chat_id: int | str, file_name: str, content: bytes, params: dict | None = None
    ) -> dict:
        """Upload ``content`` as the file ``file_name`` to the chat ``chat_id``, in one
        request of at most 50 MB, and return the message. A send that runs again sends the
        file again."""
        fields = {**(params or {}), "chat_id": chat_id}
        return await self.request(
            "sendDocument",
            # A form holds text, and Telegram reads each other value of a form as JSON.
            data={
                name: value if isinstance(value, str) else json.dumps(value)
                for name, value in fields.items()
            },
            files={"document": (file_name, content)},
        )

    async def set_webhook(self, allowed_updates: Sequence[str], params: dict | None = None) -> None:
        """Send each update of the types ``allowed_updates``, such as ``["message"]``, to the
        webhook of Druks, with the webhook secret token of the card."""
        await self.request(
            "setWebhook",
            json={
                **(params or {}),
                "url": f"{get_settings().urls.webhook_base}/_external/telegram/updates/",
                "allowed_updates": list(allowed_updates),
                "secret_token": self.webhook_secret,
            },
        )

    async def delete_webhook(self, params: dict | None = None) -> None:
        await self.request("deleteWebhook", json=params or {})
