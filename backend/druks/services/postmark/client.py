from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import PostmarkError


class PostmarkClient(ServiceClient):
    """Postmark's API, as the server API token of one server. Each call sends Postmark's JSON
    as it is, and returns Postmark's answer. A send names its message stream, because
    Postmark sends a body with no ``MessageStream`` through the stream ``outbound``."""

    name = "Postmark"
    error = PostmarkError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Accept": "application/json", "x-postmark-server-token": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"ErrorCode {error['ErrorCode']}: {error['Message']}"

    def get_error(self, response: httpx.Response, message: str) -> PostmarkError:
        try:
            error_code = response.json()["ErrorCode"]
        except (ValueError, KeyError):
            error_code = None
        return PostmarkError(message, status_code=response.status_code, error_code=error_code)

    async def send_email(self, body: dict, *, message_stream: str) -> dict:
        """Send the email ``body`` through the message stream ``message_stream``, such as
        ``outbound``, and return Postmark's answer, which holds the ``MessageID`` of the
        email: ``POST /email``. Postmark takes no idempotency key, so a send that runs again
        sends the email again. A send that gets no answer, such as after a timeout, can have
        sent the email."""
        return await self.request("POST", "/email", json={**body, "MessageStream": message_stream})

    async def send_email_with_template(self, body: dict, *, message_stream: str) -> dict:
        """Send the email that a template of the server makes, through the message stream
        ``message_stream``, and return Postmark's answer, which holds the ``MessageID`` of the
        email: ``POST /email/withTemplate``. ``body`` names the template in ``TemplateId`` or
        ``TemplateAlias``, and gives its variables in ``TemplateModel``. A send that runs
        again sends the email again, as ``send_email`` does."""
        return await self.request(
            "POST", "/email/withTemplate", json={**body, "MessageStream": message_stream}
        )

    async def get_outbound_message(self, message_id: str) -> dict:
        """The details of the email ``message_id``, with its status and its events:
        ``GET /messages/outbound/{message_id}/details``."""
        return await self.request("GET", f"/messages/outbound/{quote(message_id, safe='')}/details")
