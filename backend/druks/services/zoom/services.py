from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, auth


class Zoom(Service):
    description = (
        "A Zoom OAuth app that people sign in to their recordings through. In the Zoom App "
        "Marketplace, build a General app that the user manages. Add the redirect URL: the "
        "address of this dashboard, then /api/oauth/callback. Add the scope user:read:user, "
        "and each scope that your apps need, such as "
        "cloud_recording:read:list_user_recordings. A sign-in holds each scope of the "
        "app. Paste the client ID and the client secret here."
    )
    host = "api.zoom.us"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook secret token",
            description=(
                "The secret token of the event subscription that sends events to "
                "/_external/zoom/events/ of Druks. Leave it empty when Zoom sends none."
            ),
        )

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://zoom.us/oauth/authorize",
            token_endpoint="https://zoom.us/oauth/token",
            basic_auth=True,
            identity_endpoint="https://api.zoom.us/v2/users/me",
            # A Zoom app holds the scopes that its builder gave it. Zoom takes no scope
            # at the consent or at a refresh, so the service gives no ``access`` names:
            # a token holds each scope of the app.
            identity_key="id",
        )
