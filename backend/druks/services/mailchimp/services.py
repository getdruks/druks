from pydantic import BaseModel

from druks.services import Service, auth

from .client import MailchimpClient


class Mailchimp(Service):
    """The installation's Mailchimp account. Its API key acts as the user who created it, with
    each permission of the role of that user, in the whole account."""

    description = "Keeps audience members and drafts campaigns in Mailchimp."
    docs = "https://docs.druks.ai/services/mailchimp#connect-an-api-key"
    host = "api.mailchimp.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the account of the API key, and the role of the user who created the
        key, from ``GET /3.0/``."""
        client = MailchimpClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            account = await client.request("GET", "/")
        return {"account_name": account["account_name"], "role": account["role"]}

    @classmethod
    async def get_client(cls) -> MailchimpClient:
        """The Mailchimp calls of the API key that the card holds."""
        return MailchimpClient(cls.host, (await cls.get()).secrets["api_key"])
