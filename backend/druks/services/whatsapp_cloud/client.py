from urllib.parse import quote

from druks.services.meta import MetaClient

from .exceptions import WhatsappCloudError


class WhatsappCloudClient(MetaClient):
    """The WhatsApp Cloud API of Meta, as one business phone number. Each call sends Meta's JSON
    as it is, and returns Meta's answer."""

    name = "WhatsApp Cloud"
    error = WhatsappCloudError

    def __init__(self, api_key: str, phone_number_id: str) -> None:
        super().__init__(api_key)
        self.url = f"{self.url}/{quote(phone_number_id, safe='')}"

    async def send_message(self, body: dict) -> dict:
        """Send the message ``body``, such as a text or a template, from the phone number, and
        return Meta's answer, which holds the id of the message. Meta takes no idempotency
        key, so a send that runs again sends the message again."""
        return await self.request(
            "POST", "/messages", json={"messaging_product": "whatsapp", **body}
        )
