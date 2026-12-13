from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import WhatsappCloudError

GRAPH_VERSION = "v27.0"


class WhatsappCloudClient(ServiceClient):
    """The WhatsApp Cloud API of Meta, as one business phone number. Each call sends Meta's JSON
    as it is, and returns Meta's answer."""

    name = "WhatsApp Cloud"
    error = WhatsappCloudError

    def __init__(self, host: str, api_key: str, phone_number_id: str) -> None:
        self.url = f"https://{host}/{GRAPH_VERSION}/{quote(phone_number_id, safe='')}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        # Meta's message holds the code and the title of the error, its details the cause.
        message = error["message"]
        if details := error.get("error_data", {}).get("details"):
            message = f"{message}: {details}"
        return message

    async def send_message(self, body: dict) -> dict:
        """Send the message ``body``, such as a text or a template, from the phone number, and
        return Meta's answer, which holds the id of the message. Meta takes no idempotency
        key, so a send that runs again sends the message again."""
        return await self.request(
            "POST", "/messages", json={"messaging_product": "whatsapp", **body}
        )
