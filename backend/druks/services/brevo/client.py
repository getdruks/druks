from urllib.parse import quote
from uuid import UUID

import httpx

from druks.services.client import ServiceClient

from .exceptions import BrevoError


class BrevoClient(ServiceClient):
    """Brevo's API, as one API key of an account. Each call sends Brevo's JSON as it is, and
    returns Brevo's answer. A call names a contact by its email or its id."""

    name = "Brevo"
    error = BrevoError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"api-key": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        # Brevo leaves the code out of some errors, such as a 404.
        code = error.get("code", "")
        return f"{code}: {error['message']}" if code else error["message"]

    def get_error(self, response: httpx.Response, message: str) -> BrevoError:
        try:
            code = response.json().get("code", "")
        except ValueError:
            code = ""
        return BrevoError(message, status_code=response.status_code, code=code)

    async def get_contact(self, identifier: str | int) -> dict:
        """The contact ``identifier``, with its attributes, its lists and its blocklist state:
        ``GET /v3/contacts/{identifier}``."""
        return await self.request("GET", f"/v3/contacts/{quote(str(identifier), safe='')}")

    async def create_contact(self, body: dict) -> dict:
        """``POST /v3/contacts``, which returns the ``id`` of the new contact. Brevo refuses a
        contact that exists, unless ``body`` holds ``"updateEnabled": True``. Then Brevo
        changes what ``body`` holds of the contact that exists, and returns no ``id``."""
        return await self.request("POST", "/v3/contacts", json=body)

    async def update_contact(self, identifier: str | int, body: dict) -> None:
        """Change what ``body`` holds of the contact ``identifier``:
        ``PUT /v3/contacts/{identifier}``. ``listIds`` adds the contact to lists, and
        ``unlinkListIds`` removes it from lists."""
        await self.request("PUT", f"/v3/contacts/{quote(str(identifier), safe='')}", json=body)

    async def send_email(self, body: dict, *, idempotency_key: UUID) -> dict:
        """Send the transactional email ``body``, and return Brevo's answer, which holds the
        ``messageId`` of the email: ``POST /v3/smtp/email``. Brevo sends one email for each
        ``idempotency_key`` in 30 minutes. It refuses a send with a key that it has, with
        ``duplicate_parameter``, and sends nothing."""
        headers = {**body.get("headers", {}), "idempotencyKey": str(idempotency_key)}
        return await self.request("POST", "/v3/smtp/email", json={**body, "headers": headers})
