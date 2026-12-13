import httpx

from druks.services.client import ServiceClient

from .exceptions import HunterError

# The most email addresses that Hunter gives in one page of a Domain Search.
PAGE_SIZE = 100


class HunterClient(ServiceClient):
    """Hunter's API, as one API key. Each call sends Hunter's parameters as they are, and
    returns the ``data`` of Hunter's answer."""

    name = "Hunter"
    error = HunterError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/v2"
        # Hunter also takes the key as the query parameter api_key, which puts it in each URL
        # that a log or an error names.
        self.headers = {"X-API-KEY": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        return "; ".join(
            f"{error['id']}: {error['details']}" for error in response.json()["errors"]
        )

    def get_error(self, response: httpx.Response, message: str) -> HunterError:
        try:
            error_id = response.json()["errors"][0]["id"]
        except (ValueError, KeyError):
            error_id = ""
        return HunterError(message, status_code=response.status_code, id=error_id)

    async def request(self, method: str, path: str, **values) -> dict:
        """The ``data`` of Hunter's answer."""
        return (await self.send(method, path, **values)).json()["data"]

    async def search_domain(
        self, domain: str, params: dict | None = None, *, max_results: int
    ) -> dict:
        """Hunter's Domain Search of ``domain``: ``GET /domain-search``. Its ``emails`` holds at
        most ``max_results`` of the email addresses that Hunter knows at ``domain``, each with
        its ``confidence``, ``sources`` and ``verification``. ``params`` holds Hunter's other
        parameters, such as ``{"seniority": "executive"}``. The client reads pages of at most
        100 addresses until it holds ``max_results``, or until a page holds fewer than 100."""
        params = {**(params or {}), "domain": domain, "limit": min(max_results, PAGE_SIZE)}
        start = int(params.get("offset", 0))
        found = await self.request("GET", "/domain-search", params=params)
        page = found["emails"]
        emails = [*page]
        while len(page) == PAGE_SIZE and len(emails) < max_results:
            params = {
                **params,
                "limit": min(max_results - len(emails), PAGE_SIZE),
                "offset": start + len(emails),
            }
            page = (await self.request("GET", "/domain-search", params=params))["emails"]
            emails += page
        return {**found, "emails": emails}

    async def find_email(self, domain: str, params: dict) -> dict:
        """Hunter's most likely email address at ``domain`` for the person that ``params``
        names, with ``first_name`` and ``last_name`` or with ``full_name``:
        ``GET /email-finder``. The answer holds the address in ``email``, with its ``score``,
        ``sources`` and ``verification``. ``email`` is None when Hunter finds no address."""
        return await self.request("GET", "/email-finder", params={**params, "domain": domain})

    async def verify_email(self, email: str) -> dict:
        """Hunter's check of ``email``, with its ``status``, such as ``valid``, ``accept_all``
        or ``unknown``: ``GET /email-verifier``. Only ``valid`` is a verified address. With
        ``accept_all``, the mail server takes mail for each address of its domain, so Hunter
        cannot tell whether this one exists."""
        path = "/email-verifier"
        response = await self.send("GET", path, params={"email": email})
        if response.status_code != 200:
            # Hunter answers 202 while it still checks the address, and 222 when the mail
            # server of the address gave an answer that Hunter could not read.
            raise self.get_error(
                response,
                f"Hunter answered GET {self.url}{path} with HTTP {response.status_code} and no "
                "result. Verify the address again later.",
            )
        return response.json()["data"]
