import httpx

from .exceptions import ResendError


class ResendClient:
    """Resend's API, as one API key. Each call sends Resend's JSON as it is, and returns
    Resend's answer."""

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def request(self, method: str, path: str, **values) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers, timeout=httpx.Timeout(30.0, connect=5.0)
        ) as http:
            response = await http.request(method, f"{self.url}{path}", **values)
        if response.is_success:
            return response.json()
        try:
            error = response.json()
            name = error["name"]
            message = f"{name}: {error['message']}"
        except (ValueError, KeyError):
            # A proxy in front of Resend answers some failures with no JSON.
            name, message = "", response.reason_phrase
        raise ResendError(
            f"Resend answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{message}",
            status_code=response.status_code,
            name=name,
        )

    async def send_email(self, body: dict, *, idempotency_key: str) -> dict:
        """Send the email ``body``, and return Resend's answer, which holds the ``id`` of the
        email: ``POST /emails``. Resend sends one email for each ``idempotency_key`` in 24
        hours. A send with the same key and the same body gets the first answer, and Resend
        sends nothing."""
        return await self.request(
            "POST", "/emails", json=body, headers={"Idempotency-Key": idempotency_key}
        )
