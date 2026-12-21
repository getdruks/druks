import re

from pydantic import BaseModel, Field, SecretStr, field_validator

from druks.services import Service, auth

from .client import GitlabClient


class Gitlab(Service):
    """The installation's GitLab user. Its access token acts as that user, with the scopes of
    the token, in each project that the user can reach. The user of a project or group access
    token is a bot user, a member of the project or the group of the token only."""

    title = "GitLab"
    description = (
        "An access token of GitLab. In the project that your apps use, open Settings → Access "
        "tokens, and add a project access token with the role Reporter. On GitLab.com, project "
        "access tokens need Premium or Ultimate. On the Free tier of GitLab.com, add a personal "
        "access token as a GitLab user that is a member of only the projects that your apps "
        "use. Give the token the scope read_api, or api when an app makes issues or notes. "
        "Paste the token as the API key here. To receive the events of a project, paste the "
        "signing token of its webhook."
    )
    host = "gitlab.com"
    reads_outside_content = True
    programs = ("glab",)
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook signing token",
            description=(
                "The signing token of the GitLab webhook that sends events to "
                "/_external/gitlab/events/ of Druks. Leave it empty when GitLab sends none."
            ),
        )

        @field_validator("webhook_secret")
        @classmethod
        def _signing_token(cls, webhook_secret: SecretStr) -> SecretStr:
            # GitLab shows a signing token as whsec_ and a key of 32 bytes in base64. The
            # secret token of a webhook, which GitLab sends as it is, signs nothing.
            token = webhook_secret.get_secret_value()
            if token and not re.fullmatch(r"whsec_[A-Za-z0-9+/]{43}=", token):
                raise ValueError(
                    "The webhook signing token must be whsec_ and 44 characters, as GitLab "
                    "shows it. Paste the signing token of the webhook, not its secret token."
                )
            return webhook_secret

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the user of the token, from ``GET /user`` on GitLab.com. A project or
        group access token belongs to a bot user."""
        client = GitlabClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            user = await client.request("GET", "/user")
        return {"username": user["username"]}

    @classmethod
    async def get_client(cls) -> GitlabClient:
        """The GitLab.com client for the token on the card."""
        return GitlabClient(cls.host, (await cls.get()).secrets["api_key"])
