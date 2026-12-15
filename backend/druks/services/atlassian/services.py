import base64

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .constants import SERVICE_ACCOUNT_DOMAIN


class Atlassian(Service):
    """An Atlassian account, as its email and an API token of it. Each Atlassian service keeps
    its own card, so an operator pastes the account in the card of each."""

    abstract = True

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            # Atlassian's MCP server takes a person's token as Basic auth and a service
            # account's key as a bearer token.
            email = login.identity["email"]
            token = login.secrets["api_key"]
            if email.endswith(f"@{SERVICE_ACCOUNT_DOMAIN}"):
                return f"Bearer {token}"
            return f"Basic {base64.b64encode(f'{email}:{token}'.encode()).decode()}"
