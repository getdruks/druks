import re
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient
from druks.settings import get_settings

from .exceptions import LinkedinError

# LinkedIn supports each version of its Marketing APIs for one year.
API_VERSION = "202611"


class LinkedinClient(ServiceClient):
    name = "LinkedIn"
    error = LinkedinError

    def __init__(self, access_token: str, organization_id: str) -> None:
        self.url = "https://api.linkedin.com/rest"
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "LinkedIn-Version": API_VERSION,
            "X-Restli-Protocol-Version": "2.0.0",
        }
        self.organization = f"urn:li:organization:{organization_id}"

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["message"]

    def get_error(self, response: httpx.Response, message: str) -> LinkedinError:
        return LinkedinError(message, status_code=response.status_code)

    async def get_administrator(self) -> str:
        roles = await self.request(
            "GET",
            "/organizationAcls",
            params={"q": "roleAssignee", "role": "ADMINISTRATOR", "state": "APPROVED"},
        )
        if not roles["elements"]:
            raise LinkedinError(
                "the member who approved the install is not an administrator of a Page. "
                f"Approve the install as an administrator of the Page {self.organization}"
            )
        # LinkedIn refuses the subscription of a member who does not administer the Page.
        return roles["elements"][0]["roleAssignee"]

    async def subscribe(self, application_id: str, administrator: str) -> None:
        await self.request(
            "PUT",
            "/eventSubscriptions/(developerApplication:"
            f"{quote(f'urn:li:developerApplication:{application_id}', safe='')},"
            f"user:{quote(administrator, safe='')},"
            f"entity:{quote(self.organization, safe='')},"
            "eventType:ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS)",
            json={"webhook": f"{get_settings().urls.webhook_base}/_external/linkedin/events/"},
        )

    async def get_comment(self, comment_urn: str) -> dict:
        # LinkedIn's sample notification writes a space after the comma. Its Comments API
        # writes none.
        named = re.fullmatch(r"urn:li:comment:\((urn:li:.+), ?(\d+)\)", comment_urn)
        if not named:
            raise LinkedinError(
                f"LinkedIn named the comment {comment_urn}. Druks reads only a comment URN "
                "such as urn:li:comment:(urn:li:activity:<ID>,<comment ID>)"
            )
        thread, comment_id = named.groups()
        return await self.request(
            "GET", f"/socialActions/{quote(thread, safe='')}/comments/{quote(comment_id, safe='')}"
        )
