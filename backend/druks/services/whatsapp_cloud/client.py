from urllib.parse import quote

import httpx

from .exceptions import WhatsappCloudError

GRAPH_VERSION = "v27.0"


class WhatsappCloudClient:
    """The WhatsApp Cloud API of Meta, as one business phone number. Each call sends Meta's JSON
    as it is, and returns Meta's answer."""

    def __init__(self, host: str, api_key: str, phone_number_id: str) -> None:
        self.url = f"https://{host}/{GRAPH_VERSION}/{quote(phone_number_id, safe='')}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            error = response.json()["error"]
            # Meta's message holds the code and the title of the error, its details the cause.
            message = error["message"]
            if details := error.get("error_data", {}).get("details"):
                message = f"{message}: {details}"
        except (ValueError, KeyError):
            # A proxy in front of Meta answers some failures with no JSON.
            message = response.reason_phrase
        raise WhatsappCloudError(
            f"WhatsApp Cloud answered {method} {self.url}{path} with HTTP "
            f"{response.status_code}: {message}"
        )

    async def send_message(self, body: dict) -> dict:
        """Send the message ``body``, such as a text or a template, from the phone number, and
        return Meta's answer, which holds the id of the message. Meta takes no idempotency
        key, so a send that runs again sends the message again."""
        return await self.request(
            "POST", "/messages", json={"messaging_product": "whatsapp", **body}
        )
