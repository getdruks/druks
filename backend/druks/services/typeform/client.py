from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient
from druks.settings import get_settings

from .exceptions import TypeformError


def webhook_path(form_id: str, tag: str) -> str:
    """The path of the webhook ``tag`` of the form ``form_id``."""
    if form_id in ("", ".", ".."):
        raise TypeformError("Invalid form ID. Use the ID from the form URL.")
    if tag in ("", ".", ".."):
        raise TypeformError("Invalid webhook tag. Choose a name for the webhook.")
    return f"/forms/{quote(form_id, safe='')}/webhooks/{quote(tag, safe='')}"


class TypeformClient(ServiceClient):
    """Typeform's API at one of its hosts, as one personal access token. The client keeps
    the signing secret out of webhook results."""

    name = "Typeform"
    error = TypeformError

    def __init__(self, api_host: str, api_key: str, webhook_secret: str) -> None:
        self.url = f"https://{api_host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.webhook_secret = webhook_secret

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['code']}: {error['description']}"

    async def get_form(self, form_id: str) -> dict:
        """The form with its fields, its hidden fields and its ``_links``:
        ``GET /forms/{form_id}``. Each field has the ``id`` that its answers name, and the
        ``title`` of its question. The ``responses`` link names the host of the responses of
        the form."""
        return await self.request("GET", f"/forms/{quote(form_id, safe='')}")

    async def list_responses(self, form_id: str, params: dict | None = None) -> list[dict]:
        """One page of responses from ``GET /forms/{form_id}/responses``. Use Typeform's
        ``page_size``, ``sort``, time filters and cursors in ``params``."""
        path = f"/forms/{quote(form_id, safe='')}/responses"
        page = await self.request("GET", path, params=params)
        return page["items"]

    async def create_webhook(self, form_id: str, tag: str) -> dict:
        """Make Typeform send each response of the form ``form_id`` to Druks, signed with the
        webhook signing secret of the card: ``PUT /forms/{form_id}/webhooks/{tag}``. ``tag``
        names the webhook on the form, such as ``"druks"``. A create that runs again with the
        same tag changes that webhook, and adds no second one."""
        webhook = await self.request(
            "PUT",
            webhook_path(form_id, tag),
            json={
                "url": f"{get_settings().urls.webhook_base}/_external/typeform/events/",
                "enabled": True,
                "event_types": {"form_response": True},
                "secret": self.webhook_secret,
                "verify_ssl": True,
            },
        )
        return {key: value for key, value in webhook.items() if key != "secret"}

    async def delete_webhook(self, form_id: str, tag: str) -> None:
        """``DELETE /forms/{form_id}/webhooks/{tag}``. A delete that runs again raises
        TypeformError with HTTP 404."""
        await self.request("DELETE", webhook_path(form_id, tag))
