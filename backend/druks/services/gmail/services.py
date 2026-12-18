from dataclasses import replace

from druks.services.google import GoogleOauth
from druks.settings import load_settings

from .client import GmailClient

# The verbs of a Python app on the app server (draft, send, archive) fit under
# modify, and the app narrows the token of its sandbox to readonly. Both ride the
# consent so a narrowed token ask validates as a subset of the grant — Google nests
# readonly under modify, but the platform checks scope strings, not Google semantics.
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class Gmail(GoogleOauth):
    description = (
        "This install's Google Cloud OAuth client — the name on the consent "
        "screen. In Google Cloud Console, enable the Gmail API, create an "
        "OAuth 2.0 Client ID of type Web application, and add the authorized "
        "redirect URI shown under Client ID. Paste the ID and secret here."
    )
    required = False
    host = "gmail.googleapis.com"

    class Authentication(GoogleOauth.Authentication):
        sign_in = replace(
            GoogleOauth.Authentication.sign_in,
            # Google has no scope that makes a draft and does not send: compose and
            # modify both send.
            access={
                "read": (GMAIL_READONLY_SCOPE,),
                "compose": ("https://www.googleapis.com/auth/gmail.compose",),
                "modify": (GMAIL_MODIFY_SCOPE,),
            },
        )

    @classmethod
    def connect_fields(cls) -> list[dict]:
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

    @classmethod
    async def get_client(cls, connection) -> GmailClient:
        """The Gmail calls of the sign-in ``connection``, with a token of the whole grant."""
        return GmailClient(cls.host, await connection.get_access_token())
