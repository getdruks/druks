import httpx

from druks.services.client import ServiceClient

from .exceptions import ResendError


class ResendClient(ServiceClient):
    """Resend's API, as one API key. Each call sends Resend's JSON as it is, and returns
    Resend's answer."""

    name = "Resend"
    error = ResendError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['name']}: {error['message']}"

    def get_error(self, response: httpx.Response, message: str) -> ResendError:
        try:
            name = response.json()["name"]
        except (ValueError, KeyError):
            name = ""
        return ResendError(message, status_code=response.status_code, name=name)

    async def send_email(self, body: dict, *, idempotency_key: str) -> dict:
        """Send the email ``body``, and return Resend's answer, which holds the ``id`` of the
        email: ``POST /emails``. Resend sends one email for each ``idempotency_key`` in 24
        hours. A send with the same key and the same body gets the first answer, and Resend
        sends nothing."""
        return await self.request(
            "POST", "/emails", json=body, headers={"Idempotency-Key": idempotency_key}
        )
