from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from druks.services.atlassian import Atlassian

from .client import ConfluenceClient


class Confluence(Atlassian):
    """The installation's Atlassian account on one Confluence Cloud site. Its scoped API token
    acts with the scopes of the token, within the permissions of the account."""

    description = (
        "An Atlassian account and an API token with scopes of it. Druks reads and writes "
        "Confluence pages as the account, through Atlassian's API gateway. In [API tokens]"
        "(https://id.atlassian.com/manage-profile/security/api-tokens), select Create API token "
        "with scopes, choose the app Confluence, and select the scopes read:space:confluence, "
        "read:page:confluence and write:page:confluence. The cloud ID is cloudId at "
        "https://<site>.atlassian.net/_edge/tenant_info. Druks reads one space of the site to "
        "check the token. The API key is the API token."
    )
    host = "api.atlassian.com"
    reads_outside_content = True
    # Confluence has no server of its own. Atlassian's server, which Jira signs in to, reads
    # its pages too.
    outside_items = {
        "getConfluenceContent": "{contentId}",
        "listConfluenceComments": "{contentId}",
        "searchConfluence": "{cql}",
    }
    required = False

    class Settings(BaseModel):
        cloud_id: str = Field(
            title="Cloud ID",
            description=(
                "The ID of your Confluence site: cloudId at "
                "https://<site>.atlassian.net/_edge/tenant_info, such as "
                "https://acme.atlassian.net/_edge/tenant_info for https://acme.atlassian.net."
            ),
        )
        email: str = Field(title="Email", description="The Atlassian account that owns the token.")

        @field_validator("cloud_id")
        @classmethod
        def check_cloud_id(cls, value: str) -> str:
            return str(UUID(value))

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Read one space of the site through Atlassian's gateway with the cloud ID, the email
        and the API token: ``GET /spaces``. Atlassian refuses wrong or expired credentials with
        HTTP 401."""
        token = settings.api_key.get_secret_value()
        client = ConfluenceClient(settings.cloud_id, settings.email, token)
        with client.connecting():
            await client.request("GET", "/spaces", params={"limit": 1})
        return {}

    @classmethod
    async def get_client(cls) -> ConfluenceClient:
        """The Confluence calls of the Atlassian account that the card holds."""
        login = await cls.get()
        return ConfluenceClient(
            login.identity["cloud_id"], login.identity["email"], login.secrets["api_key"]
        )
