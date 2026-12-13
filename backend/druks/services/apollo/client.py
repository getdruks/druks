import httpx

from druks.services.client import ServiceClient

from .exceptions import ApolloError

PERSON_IDENTIFIERS = {
    "id",
    "name",
    "first_name",
    "last_name",
    "email",
    "hashed_email",
    "organization_name",
    "domain",
    "linkedin_url",
}


class ApolloClient(ServiceClient):
    """Apollo's API, as one API key of a workspace. Each call sends Apollo's parameters as
    they are, with the names that Apollo's reference gives them, such as ``person_titles[]``,
    and returns Apollo's answer. A search returns the one page that it names."""

    name = "Apollo"
    error = ApolloError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/api/v1"
        self.headers = {"x-api-key": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        if details := error.get("error_details"):
            return f"{details['code']}: {details['message']}"
        # Apollo has not moved each error to error_details yet. Such an error holds its text
        # in error, or in message.
        return error.get("error") or error["message"]

    def get_error(self, response: httpx.Response, message: str) -> ApolloError:
        try:
            code = response.json()["error_details"]["code"]
        except (ValueError, KeyError):
            code = ""
        return ApolloError(message, status_code=response.status_code, code=code)

    async def search_people(self, filters: dict, *, per_page: int, page: int = 1) -> dict:
        """One page of the people of Apollo's database that ``filters`` find:
        ``POST /mixed_people/api_search``. ``filters`` are Apollo's parameters, such as
        ``{"person_titles[]": ["head of sales"], "q_organization_domains_list[]": ["acme.com"]}``.
        The page holds at most ``per_page`` people, up to 100, and the ``total_entries`` that
        ``filters`` find. A person holds the ``id`` that ``enrich_person`` takes, and no email
        or phone number. The search spends no credits."""
        return await self.request(
            "POST",
            "/mixed_people/api_search",
            params={**filters, "page": page, "per_page": per_page},
        )

    async def search_organizations(self, filters: dict, *, per_page: int, page: int = 1) -> dict:
        """One page of the companies of Apollo's database that ``filters`` find:
        ``POST /mixed_companies/search``. ``filters`` are Apollo's parameters, such as
        ``{"q_organization_name": "Acme"}``. The page holds at most ``per_page`` companies in
        ``organizations``, up to 100, and Apollo's ``pagination``. Each page spends one credit,
        and a search that runs again spends it again."""
        return await self.request(
            "POST",
            "/mixed_companies/search",
            params={**filters, "page": page, "per_page": per_page},
        )

    async def enrich_person(self, identifiers: dict, *, reveal_personal_emails: bool) -> dict:
        """The person that ``identifiers`` match, such as ``{"id": person["id"]}`` of a search
        or ``{"email": "ana@acme.com"}``: ``POST /people/match``. The ``person`` of the answer
        holds Apollo's ``id`` and ``match_confidence``. With ``reveal_personal_emails``, Apollo
        also gives the personal emails that it has. Apollo charges credits when it finds data,
        and an enrichment that runs again can charge them again."""
        if identifiers.keys() - PERSON_IDENTIFIERS:
            raise ApolloError("Use only identifiers. Pass reveal_personal_emails separately.")
        return await self.request(
            "POST",
            "/people/match",
            params={**identifiers, "reveal_personal_emails": reveal_personal_emails},
        )

    async def enrich_organization(self, identifiers: dict) -> dict:
        """The company that ``identifiers`` match, such as ``{"domain": "acme.com"}``:
        ``GET /organizations/enrich``. It spends one credit, and an enrichment that runs again
        can spend one again."""
        return await self.request("GET", "/organizations/enrich", params=identifiers)
