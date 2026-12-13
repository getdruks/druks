from urllib.parse import quote

from pydantic import BaseModel, Field

from druks.services import Service, auth

from .client import VercelClient


class Vercel(Service):
    """The installation's Vercel team. Its access token acts for the Vercel user who made it,
    on each project that the scope of the token reaches."""

    description = (
        "An access token of a Vercel user, scoped to one team. In Vercel, open "
        "[Account Tokens](https://vercel.com/account/tokens) and name the token. Under Scope, "
        "select the team of your projects, then All Projects. Choose an expiration, click "
        "Create, and paste the token as the API key here. Copy the team ID from the team's "
        "Settings → General."
    )
    host = "api.vercel.com"
    required = False

    class Settings(BaseModel):
        team_id: str = Field(
            title="Team ID",
            description=(
                "The ID of the Vercel team of your projects, such as "
                "team_1a2b3c4d5e6f7g8h9i0j1k2l. Each call of Druks acts on this team."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The slug of the team, from ``GET /v2/teams/{teamId}``. Vercel refuses a token whose
        scope does not reach the team."""
        client = VercelClient(cls.host, settings.api_key.get_secret_value(), settings.team_id)
        with client.connecting():
            team = await client.request("GET", f"/v2/teams/{quote(settings.team_id, safe='')}")
        return {"team_slug": team["slug"]}

    @classmethod
    async def get_client(cls) -> VercelClient:
        """The Vercel calls of the access token that the card holds, on the team of the card."""
        card = await cls.get()
        return VercelClient(cls.host, card.secrets["api_key"], card.identity["team_id"])
