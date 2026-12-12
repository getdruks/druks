import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import MailchimpClient
from .exceptions import MailchimpError

logger = logging.getLogger(__name__)


class Mailchimp(Service):
    """The installation's Mailchimp account. Its API key acts as the user who created it, with
    each permission of the role of that user, in the whole account."""

    description = (
        "An API key of your Mailchimp account. A user with the role Manager, Admin or Owner "
        "creates it in Mailchimp: click the profile icon, then Profile, then Extras → API "
        "keys, then Create A Key. The key acts as that user, with each permission of the role "
        "of the user, in the whole account. A key that Mailchimp makes on or after June 22, "
        "2026 expires one year after Mailchimp makes it. Paste the key as the API key here."
    )
    host = "api.mailchimp.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the account of the API key, and the role of the user who created the
        key, from ``GET /3.0/``."""
        client = MailchimpClient(cls.host, settings.api_key.get_secret_value())
        try:
            account = await client.request("GET", "/")
        except MailchimpError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Mailchimp: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Mailchimp. Try again.") from error
        return {"account_name": account["account_name"], "role": account["role"]}

    @classmethod
    async def get_client(cls) -> MailchimpClient:
        """The Mailchimp calls of the API key that the card holds."""
        return MailchimpClient(cls.host, (await cls.get()).secrets["api_key"])
