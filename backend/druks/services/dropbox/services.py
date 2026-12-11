from druks.services import OauthExchangeError, Service, auth

from .client import DropboxClient
from .exceptions import DropboxError


class Dropbox(Service):
    # No host: Dropbox answers on two hosts, and a box sends a sign-in to one host only.
    description = (
        "A Dropbox app that people sign in to their Dropbox through. In the Dropbox App "
        "Console, create an app with Scoped access and the access type Full Dropbox. Under "
        "OAuth 2, add the redirect URI: the address of this dashboard, then "
        "/api/oauth/callback. Under Permissions, enable account_info.read and each scope that "
        "your apps need: files.metadata.read, files.metadata.write, files.content.read and "
        "files.content.write. "
        "Paste the App key as the client ID and the App secret as the client secret here."
    )
    required = False

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://www.dropbox.com/oauth2/authorize",
            token_endpoint="https://api.dropboxapi.com/oauth2/token",
            # Dropbox grants a refresh token only when the consent asks for offline access.
            extra_authorize_params={"token_access_type": "offline"},
            identity_scopes=("account_info.read",),
            identity_key="account_id",
            access={
                "read": ("files.metadata.read", "files.content.read"),
                "write": (
                    "files.metadata.read",
                    "files.metadata.write",
                    "files.content.read",
                    "files.content.write",
                ),
            },
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            # Dropbox takes users/get_current_account only as a POST.
            try:
                account = await DropboxClient(access_token).call("users/get_current_account")
            except DropboxError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            return {
                "account_id": account["account_id"],
                "email": account["email"],
                "name": account["name"]["display_name"],
            }

    @classmethod
    async def get_client(cls, connection) -> DropboxClient:
        """The Dropbox calls of the sign-in ``connection``, with a token of the whole grant."""
        return DropboxClient(await connection.get_access_token())
