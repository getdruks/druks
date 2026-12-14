import logging

import httpx

from druks.services import OauthExchangeError, Service, auth

from .client import CanvaClient
from .exceptions import CanvaError

logger = logging.getLogger(__name__)


class Canva(Service):
    """Canva, as each person who signs in through the installation's Canva app. A sign-in acts
    as its Canva user, with the scopes that the apps of the installation ask for."""

    description = (
        "A public or private app of Canva that people sign in to their designs through. In "
        "Canva's Developer Portal, under Outside Canva, add the address of this dashboard, then "
        "/api/oauth/callback, to the redirect URLs, and select the scopes profile:read, "
        "design:meta:read, design:content:read and design:content:write. Generate a client "
        "secret. Paste the client ID and the client secret of the app here. Each person then "
        "signs in to Canva in Settings, and Druks acts as that person."
    )
    host = "api.canva.com"
    required = False

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://www.canva.com/api/oauth/authorize",
            token_endpoint="https://api.canva.com/rest/v1/oauth/token",
            # Canva recommends HTTP Basic for the client credentials on its token endpoint.
            basic_auth=True,
            # The read of the name of the user needs profile:read.
            identity_scopes=("profile:read",),
            identity_key="user_id",
            # A list and a read need design:meta:read, an export design:content:read, and a
            # create design:content:write.
            access={
                "read": ("design:meta:read", "design:content:read"),
                "write": ("design:meta:read", "design:content:read", "design:content:write"),
            },
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The Canva user of the sign-in, the team of the user, and the name that Canva
            shows for the user: ``GET /v1/users/me`` and ``GET /v1/users/me/profile``."""
            client = CanvaClient(access_token)
            try:
                user = (await client.request("GET", "/users/me"))["team_user"]
                profile = (await client.request("GET", "/users/me/profile"))["profile"]
            except CanvaError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Canva: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Canva", context={}
                ) from error
            return {
                "user_id": user["user_id"],
                "team_id": user["team_id"],
                "name": profile["display_name"],
            }

        @classmethod
        def is_grant_revoked(cls, response: httpx.Response) -> bool:
            # Canva names the error of its token endpoint in code, not in RFC 6749's error. It
            # answers invalid_grant to a refresh token that is invalid, expired, or revoked.
            return response.status_code == 400 and response.json().get("code") == "invalid_grant"

    @classmethod
    async def get_client(cls, connection) -> CanvaClient:
        """The Canva calls of the sign-in ``connection``, as its Canva user."""
        return CanvaClient(await connection.get_access_token())
