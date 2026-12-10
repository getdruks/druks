from druks.services import Service, auth


class GoogleOauth(Service):
    """A Google Cloud OAuth client that people sign in through. Each Google service keeps
    its own card and its own sign-ins, because a sandbox sends a sign-in to the one host
    of its service. An operator can paste one client in the card of each."""

    abstract = True

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
            token_endpoint="https://oauth2.googleapis.com/token",
            # Google grants a refresh token only when the consent asks for offline
            # access, and only re-issues one on an explicit re-consent.
            extra_authorize_params={"access_type": "offline", "prompt": "consent"},
            identity_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
            identity_scopes=("openid", "email"),
            # The stable subject id keys a re-sign-in to its existing connection, so an
            # account keeps its row across a revoke and reconnect.
            identity_key="sub",
        )
