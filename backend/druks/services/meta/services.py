import logging
from typing import ClassVar

import httpx

from druks.services import Service, auth
from druks.services.exceptions import OauthExchangeError, ServiceNotConnectedError

from .client import MetaClient
from .constants import GRAPH_VERSION
from .exceptions import MetaError

logger = logging.getLogger(__name__)


class MetaOauth(Service):
    """A Meta app that a person installs with Facebook Login. Each Meta service with an
    install signs in here."""

    abstract = True
    webhook_secret_stored_in = "client_secret"
    preview_inputs = {"text": ("text", "markdown"), "file": ("file",), "cover": ("file",)}

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint=f"https://www.facebook.com/{GRAPH_VERSION}/dialog/oauth",
            token_endpoint=f"https://graph.facebook.com/{GRAPH_VERSION}/oauth/access_token",
        )
        page_fields: ClassVar[tuple[str, ...]] = ()
        subscribed_fields: ClassVar[tuple[str, ...]]
        no_page_reason: ClassVar[str]

        @classmethod
        def get_account(cls, page: dict) -> tuple[str, str] | None:
            """The ID and the name of the account of the Page ``page``, or nothing when it
            has none."""
            raise NotImplementedError

        @classmethod
        async def complete_install(cls, tokens: dict) -> dict:
            """Subscribe the Meta app to each Page that the person manages and that gives an
            account. Keep the name of each account by its ID on the card, and return the
            access token of the Page of each account for the grant. The token of a Page does
            not end, and the token of the person ends after about 60 days."""
            try:
                pages = [
                    page
                    for page in await MetaClient(tokens["access_token"]).list_pages(cls.page_fields)
                    if "MANAGE" in page.get("tasks", []) and cls.get_account(page)
                ]
                for page in pages:
                    await MetaClient(page["access_token"]).subscribe(
                        page["id"], cls.subscribed_fields
                    )
            except MetaError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Meta: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Meta", context={}
                ) from error
            if not pages:
                raise OauthExchangeError(cls.service.slug, cls.no_page_reason, context={})
            names = {}
            access_tokens = {}
            for page in pages:
                account, name = cls.get_account(page)
                names[account] = name
                access_tokens[account] = page["access_token"]
            row = await cls.service.get()
            row.identity = {**row.identity, "accounts": names}
            return {"access_tokens": access_tokens}

    @classmethod
    async def list_granted_accounts(cls) -> dict[str, str]:
        """The name of each account of the card by its ID, in the order of the names, while
        the grant of the install holds the tokens."""
        accounts = {}
        if await cls.get_grant():
            row = await cls.get()
            names = row.identity["accounts"]
            accounts = {account: names[account] for account in sorted(names, key=names.get)}
        return accounts

    @classmethod
    async def get_access_tokens(cls) -> dict[str, str]:
        """The access token of the Page of each account of the card, from the grant of the
        install."""
        grant = await cls.get_grant()
        if not grant:
            raise ServiceNotConnectedError(cls.slug)
        return grant.secrets["access_tokens"]
