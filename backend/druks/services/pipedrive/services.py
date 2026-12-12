import logging
import re

import httpx
from pydantic import BaseModel, Field, field_validator

from druks.services import Service, ServiceConnectError, auth

from .client import PipedriveClient
from .exceptions import PipedriveError

logger = logging.getLogger(__name__)


class Pipedrive(Service):
    """The installation's Pipedrive company. Its API token acts as one user of the company,
    with each permission of the user."""

    # No host: each company has a host of its own, its company domain under pipedrive.com.
    description = (
        "An API token of a user of your Pipedrive company. Sign in to Pipedrive as the user "
        "whose access your apps need. Click the name of the account at the top right, then "
        "Company settings → Personal preferences → API, and copy the API token. Paste it as "
        "the API key here. The token acts as that user, with each permission of the user. "
        "Druks keeps it on the app server, and no sandbox gets it."
    )
    required = False

    class Settings(BaseModel):
        company_domain: str = Field(
            title="Company domain",
            description=(
                "The name before .pipedrive.com in the address of your company in Pipedrive, "
                "such as acme for https://acme.pipedrive.com."
            ),
        )

        @field_validator("company_domain")
        @classmethod
        def _name_under_pipedrive(cls, company_domain: str) -> str:
            # Each call sends the API token to https://<company_domain>.pipedrive.com, so the
            # domain is one name, with no dot and no slash.
            if not re.fullmatch(r"[a-z0-9-]+", company_domain):
                raise ValueError(
                    "The company domain is the name before .pipedrive.com in the address of "
                    "your company in Pipedrive, such as acme."
                )
            return company_domain

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the company and the email of the user of the API token, from
        ``GET /api/v1/users/me``, which has no v2. Pipedrive names the company domain of the
        token there, and the card refuses another one."""
        client = PipedriveClient(settings.company_domain, settings.api_key.get_secret_value())
        try:
            user = (await client.request("GET", "/api/v1/users/me"))["data"]
        except PipedriveError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API token.
            logger.warning("Druks could not reach Pipedrive: %s", type(error).__name__)
            raise ServiceConnectError(
                "Druks could not reach Pipedrive. Check the company domain, and try again."
            ) from error
        if user["company_domain"] != settings.company_domain:
            raise ServiceConnectError(
                f"This API token belongs to the company domain {user['company_domain']}. "
                f"Enter {user['company_domain']} as the company domain."
            )
        return {"company_name": user["company_name"], "email": user["email"]}

    @classmethod
    async def get_client(cls) -> PipedriveClient:
        """The Pipedrive calls of the API token that the card holds, at its company domain."""
        card = await cls.get()
        return PipedriveClient(card.identity["company_domain"], card.secrets["api_key"])
