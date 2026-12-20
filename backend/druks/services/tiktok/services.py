import httpx

from druks.services import Service, auth
from druks.services.exceptions import OauthExchangeError, OauthRefreshError
from druks.services.oauth import OauthClient
from druks.settings import get_settings

from .client import TiktokClient

SCOPES = (
    "user.info.basic",
    "comment.list",
    "comment.list.manage",
    "message.list.read",
    "message.list.send",
)
REFRESH_ENDPOINT = "https://business-api.tiktok.com/open_api/v1.3/tt_user/oauth2/refresh_token/"


class Tiktok(Service):
    title = "TikTok"
    description = (
        "Your developer app of the TikTok API for Business, and your TikTok account. In the "
        "app, add the TikTok account holder redirect URL: the address of this dashboard, then "
        "/api/oauth/callback/ with the slash. Paste the App ID as the Client ID and the Secret "
        "as the Client secret here, and save. Then click Install, and approve as the TikTok "
        "account."
    )
    required = False

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint="https://www.tiktok.com/v2/auth/authorize/?client_key={client_id}",
            token_endpoint="https://business-api.tiktok.com/open_api/v1.3/tt_user/oauth2/token/",
            install_params={"scope": ",".join(SCOPES)},
        )

        @classmethod
        async def get_install_endpoint(cls) -> str:
            """TikTok's page where the TikTok account approves the app that ``client_key``
            names."""
            return cls.oauth.authorization_endpoint.format(**(await cls.service.get()).identity)

        @classmethod
        async def post_token(
            cls,
            http: httpx.AsyncClient,
            token_endpoint: str,
            data: dict,
            *,
            client_id: str,
            client_secret: str,
            basic_auth: bool,
            headers: dict[str, str],
        ) -> httpx.Response:
            """TikTok's answer, as RFC 6749 shapes it. TikTok takes JSON, names the code
            ``auth_code``, and renews a token at an endpoint of its own. It answers with
            the grant in ``data``, and it refuses with HTTP 200 and a ``code`` other than
            0."""
            request = {
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": data["grant_type"],
            }
            if data["grant_type"] == "refresh_token":
                token_endpoint = REFRESH_ENDPOINT
                request["refresh_token"] = data["refresh_token"]
            else:
                request["auth_code"] = data["code"]
                request["redirect_uri"] = data["redirect_uri"]
            response = await http.post(
                token_endpoint, json=request, headers=headers, follow_redirects=False
            )
            if not response.is_success:
                return response
            answer = response.json()
            if not answer["code"]:
                return httpx.Response(response.status_code, json=answer["data"])
            reason = f"TikTok refused the grant with code {answer['code']}: {answer['message']}"
            if data["grant_type"] == "refresh_token":
                raise OauthRefreshError(cls.service.slug, reason)
            raise OauthExchangeError(cls.service.slug, reason, context={})

        @classmethod
        async def complete_install(cls, tokens: dict) -> None:
            """Keep the business ID of the account that approved on the card: the ID that
            TikTok gives the app for the account, the ``open_id`` of the grant. Each call
            and each event names the account by it."""
            row = await cls.service.get()
            row.identity = {**row.identity, "business_id": tokens["open_id"]}

    @classmethod
    async def get_oauth_client(cls) -> OauthClient:
        """The OAuth client of the card. TikTok takes only a redirect URL that ends with a
        slash, so TikTok returns to the callback of Druks with the slash."""
        client = await super().get_oauth_client()
        client.redirect_uri = (
            client.redirect_uri or f"{get_settings().urls.endpoint.rstrip('/')}/api/oauth/callback/"
        )
        return client

    @classmethod
    async def get_client(cls) -> TiktokClient:
        return TiktokClient(await cls.get_access_token())
