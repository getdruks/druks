from typing import ClassVar

from druks.browser.constants import CARD_MESSAGE, SESSION_SIGNED_OUT_SIGNAL
from druks.browser.enums import BrowserSessionStatus
from druks.durable.exceptions import FatalError
from druks.exceptions import DruksError, ValidationError


class BrowserApiError(DruksError):
    # Raised from a browser route; the app maps it to this status with its
    # message as the detail, so routes stay a single line and never hand-map.
    status_code: ClassVar[int] = 500


class BrowserProfileExistsError(BrowserApiError):
    status_code = 409

    def __init__(self, site: str) -> None:
        super().__init__(
            f"You have a browser profile for {site!r}. Sign in to that profile, or delete it first."
        )


class BrowserProfileSharedError(BrowserApiError):
    status_code = 409

    def __init__(self, site: str, owner: str) -> None:
        super().__init__(
            f"{owner} shares a browser profile for {site!r}. A site has one shared profile. "
            "Ask the owner to turn Everyone off, or keep yours to yourself."
        )


class BrowserSiteInvalidError(ValidationError):
    def __init__(self, site: str) -> None:
        super().__init__(
            f"{site!r} is not a site. Give a bare host with no scheme, port or path, "
            "for example linkedin.com."
        )


class BrowserSessionNoAccountError(DruksError):
    def __init__(self, name: str) -> None:
        super().__init__(
            f"Browser session {name} has no account to borrow for. Its account picks the "
            "browser profile, so borrow it inside a run or a request."
        )


class BrowserSessionNotReadyError(DruksError):
    def __init__(self, site: str, status: str | None) -> None:
        if status == BrowserSessionStatus.STALE:
            message = (
                f"The browser profile for {site!r} is stale. Its owner signs in again "
                "at Settings → Connections → Browser."
            )
        elif status:
            message = (
                f"Nobody has signed in to the browser profile for {site!r} yet. Its owner "
                "signs in at Settings → Connections → Browser."
            )
        else:
            message = (
                f"No browser profile for {site!r} is ready: you have none, and nobody shares "
                "one. Sign in at Settings → Connections → Browser, or ask the owner of a "
                "profile to turn Everyone on."
            )
        super().__init__(message)


class BrowserSessionSignedOutError(FatalError):
    # Raised by app code inside a borrow when the site bounced the login.
    # The door stamps which profile; the run fails under this code and announces
    # the bounce, and a subscriber marks that profile stale. Nothing to catch.
    code = "browser_session_signed_out"
    broadcast_topic = SESSION_SIGNED_OUT_SIGNAL
    # An anonymous borrow has no profile, so its bounce stamps none.
    profile_id: str = ""

    @property
    def broadcast_facts(self) -> dict[str, str]:
        return {"profile_id": self.profile_id}


class BrowserLaunchError(BrowserApiError):
    status_code = 502

    def __init__(self, site: str, detail: str) -> None:
        super().__init__(f"The browser for {site!r} did not open: {detail}")


class BrowserExportError(BrowserApiError):
    status_code = 502

    def __init__(self, site: str, detail: str) -> None:
        super().__init__(f"The browser profile for {site!r} did not export: {detail}")


class BrowserSessionWriterLockedError(DruksError):
    def __init__(self, site: str) -> None:
        super().__init__(
            f"The browser profile for {site!r} already has a persisting writer. Another run "
            "uses it now. Run again when that run ends."
        )


class BrowserClientMissingError(DruksError):
    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name}.playwright() needs Playwright, and the app does not install it. "
            "Add playwright to the app's dependencies, or borrow with .pinchtab() or .cdp()."
        )


class BrowserCommandError(BrowserApiError):
    # The browser's own refusal, with its reason: a browser tool returns it to the
    # agent, which then corrects its ref or its JavaScript.
    status_code = 400

    def __init__(self, command: str, detail: str) -> None:
        super().__init__(f"Browser {command} failed: {detail}")


class AgentBrowserGoneError(BrowserApiError):
    status_code = 409

    def __init__(self) -> None:
        super().__init__("This key drives no browser.")


class TurnBrowserMissingError(BrowserApiError):
    status_code = 409

    def __init__(self) -> None:
        super().__init__("This turn has no browser. Open a page with browser_navigate first.")


class BrowserOutsideTurnError(BrowserApiError):
    status_code = 409

    def __init__(self) -> None:
        super().__init__(
            "No turn runs in this conversation. The browser tools work only during a turn "
            "in a chat."
        )


class BrowserScheduleError(BrowserApiError):
    status_code = 409

    def __init__(self) -> None:
        super().__init__("A schedule gets no browser. Use the browser tools in a chat turn.")


class BrowserAddressInvalidError(ValidationError):
    def __init__(self, url: str) -> None:
        super().__init__(f"{url!r} is not a page. Give an http or https address with a host.")


class BrowserLoginNotReadyError(BrowserApiError):
    """``link`` is where the person signs in. None means that the web chat shows the
    person a card under the reply."""

    status_code = 409

    def __init__(self, site: str, status: str | None, link: str | None) -> None:
        self.site = site
        if status == BrowserSessionStatus.STALE:
            reason = f"The login for {site} is signed out."
        elif status:
            reason = f"Nobody has signed in to the browser profile for {site} yet."
        else:
            reason = f"The person has no login for {site}."
        if link:
            ending = (
                f"Give the person this link to sign in: {link}. Then end your turn. The person "
                "asks again after they sign in."
            )
        else:
            ending = CARD_MESSAGE.format(button="Sign in", action="signs in")
        super().__init__(f"{reason} {ending}")


class BrowserNotAllowedError(BrowserApiError):
    """``link`` is where the person allows the agent. None means that the web chat shows
    the person a card under the reply."""

    status_code = 403

    def __init__(self, site: str, link: str | None) -> None:
        self.site = site
        reason = f"You are not allowed yet to use the person's login for {site}."
        if link:
            ending = (
                f"Give the person this link to allow it: {link}. Then end your turn. The person "
                "asks again after they allow it."
            )
        else:
            ending = CARD_MESSAGE.format(button="Allow", action="allows it")
        super().__init__(f"{reason} {ending}")


class BrowserLoginWindowGoneError(BrowserApiError):
    status_code = 410

    def __init__(self) -> None:
        super().__init__("This login window is no longer open.")


class BrowserVncError(DruksError):
    # A malformed VNC handshake on the bridge — the socket closes, no HTTP body.
    ...
