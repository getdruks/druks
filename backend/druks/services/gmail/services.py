from typing import Any

from druks.services import Service, auth
from druks.settings import load_settings

# The verbs of a Python app on the app server (draft, send, archive) fit under
# modify, and the app narrows the token of its sandbox to readonly. Both ride the
# consent so a narrowed token ask validates as a subset of the grant — Google nests
# readonly under modify, but the platform checks scope strings, not Google semantics.
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class Gmail(Service):
    """The appliance's own Google OAuth client — the name on the consent screen.
    The platform renders the connect card, owns the sign-in flow, and stamps
    each mailbox the user signs in as a platform ``oauth_connections`` row."""

    description = (
        "This install's Google Cloud OAuth client — the name on the consent "
        "screen. In Google Cloud Console, enable the Gmail API, create an "
        "OAuth 2.0 Client ID of type Web application, and add the authorized "
        "redirect URI shown under Client ID. Paste the ID and secret here. "
        "On the OAuth consent screen, leave Publishing status as Testing and "
        "add the Google account you'll sign in as a Test user — Gmail scopes "
        "are restricted, so anyone else gets 403 access_denied. Signing a "
        "mailbox in then opens Google."
    )
    host = "gmail.googleapis.com"
    reads_outside_content = True

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
            token_endpoint="https://oauth2.googleapis.com/token",
            # Google grants a refresh token only when the consent asks for offline
            # access, and only re-issues one on an explicit re-consent.
            extra_authorize_params={"access_type": "offline", "prompt": "consent"},
            identity_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
            identity_scopes=("openid", "email"),
            # The stable subject id keys a re-sign-in to its existing connection, so a
            # mailbox keeps its row across a revoke and reconnect.
            identity_key="sub",
            # Google has no scope that makes a draft and does not send: compose and
            # modify both send.
            access={
                "read": (GMAIL_READONLY_SCOPE,),
                "compose": ("https://www.googleapis.com/auth/gmail.compose",),
                "modify": (GMAIL_MODIFY_SCOPE,),
            },
        )

    @classmethod
    def connect_fields(cls) -> list[dict[str, Any]]:
        fields = super().connect_fields()
        try:
            endpoint = load_settings().urls.endpoint.rstrip("/")
        except Exception:  # noqa: BLE001 — help text, not a failed connect
            endpoint = ""
        redirect = (
            f"{endpoint}/api/oauth/callback"
            if endpoint
            else "https://<this-dashboard>/api/oauth/callback"
        )
        helps = {
            "client_id": (
                "Google Cloud → APIs & Services → Credentials → your OAuth 2.0 "
                "Client ID. Application type must be Web application. "
                f"Authorized redirect URI: {redirect}"
            ),
            "client_secret": (
                "The secret for that same client. Google shows it once when you create the client."
            ),
        }
        for field in fields:
            field["help"] = helps.get(field["name"], field["help"])
        return fields
