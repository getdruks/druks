from typing import ClassVar

from druks.browser.constants import SESSION_SIGNED_OUT_SIGNAL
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

    def __init__(self, site: str) -> None:
        super().__init__(
            f"This installation has a shared browser profile for {site!r}. A site has one "
            "shared profile. Sign in to that profile, or delete it first."
        )


class BrowserSiteInvalidError(ValidationError):
    def __init__(self, site: str) -> None:
        super().__init__(
            f"{site!r} is not a site. Give a bare host with no scheme, port or path, "
            "for example atlas.example."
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
                f"The browser profile for {site!r} is stale. Its person logs in again on "
                "the Browsers page. An admin does so for a shared profile."
            )
        elif status:
            message = (
                f"Nobody has signed in to the browser profile for {site!r} yet. Its person "
                "logs in on the Browsers page. An admin does so for a shared profile."
            )
        else:
            message = (
                f"No browser profile for {site!r} is ready: you have none, and this "
                "installation has no shared one. Make a profile on the Browsers page, or ask "
                "an admin to make a shared one."
            )
        super().__init__(message)


class BrowserSessionSignedOutError(FatalError):
    # App code raises this inside a borrow when the site refuses the login. Druks
    # puts the profile of the borrow on it. The workflow fails with this code, and a
    # subscriber marks that profile stale. App code does not catch it.
    code = "browser_session_signed_out"
    broadcast_topic = SESSION_SIGNED_OUT_SIGNAL
    # A borrow with no site has no profile, so this stays empty.
    profile_id: str = ""

    @property
    def broadcast_facts(self) -> dict[str, str]:
        return {"profile_id": self.profile_id}


class BrowserProfileNeededError(FatalError):
    """The agent of a workflow that a person started needs a profile of that person. The
    person has not allowed the workflow to use it, or it is not Ready. The workflow waits
    for the person, and then the step runs again."""

    def __init__(self, profile_id: str, site: str, *, is_ready: bool) -> None:
        self.profile_id = profile_id
        self.site = site
        self.is_ready = is_ready
        super().__init__(
            f"The workflow needs your browser profile for {site}. Allow the workflow to "
            "use the profile, or sign in to the profile."
        )


class BrowserLaunchError(BrowserApiError):
    status_code = 502

    def __init__(self, name: str | None, detail: str) -> None:
        """``name`` is the site of the browser, or else its session. The browser of a chat
        and the browser of a step of a manifest file have neither."""
        browser = f"The browser for {name!r}" if name else "The browser"
        super().__init__(f"{browser} did not open: {detail}")


class BrowserExportError(BrowserApiError):
    status_code = 502

    def __init__(self, site: str | None, detail: str) -> None:
        """``site`` is the site of the browser. A browser that opens each site has none."""
        browser = f"The browser for {site!r}" if site else "The browser"
        super().__init__(f"{browser} did not export its state: {detail}")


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
        super().__init__("No browser is open. Open a page with browser_navigate first.")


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


class BrowserPageOutsideSiteError(ValidationError):
    def __init__(self, url: str, site: str) -> None:
        super().__init__(
            f"{url!r} is not a page of {site}, the site of the page that browser_navigate "
            f"opened last. When {site} sent you to a sign-in page, give the address of the "
            f"page of {site} that you need. When you need a page of another site, open it "
            "with browser_navigate first."
        )


class BrowserProfileNotReadyError(BrowserApiError):
    """``ending`` tells the agent how the person signs in."""

    status_code = 409

    def __init__(self, site: str, status: str, ending: str) -> None:
        if status == BrowserSessionStatus.STALE:
            reason = f"The browser profile for {site} is signed out."
        else:
            reason = f"Nobody has signed in to the browser profile for {site} yet."
        super().__init__(f"{reason} {ending}")


class BrowserNotAllowedError(BrowserApiError):
    """``ending`` tells the agent how the person allows it."""

    status_code = 403

    def __init__(self, site: str, ending: str) -> None:
        super().__init__(
            "The person has not allowed you in this chat to use the browser profile for "
            f"{site}. {ending}"
        )


class BrowserCardAnsweredError(BrowserApiError):
    status_code = 409

    def __init__(self) -> None:
        super().__init__("A later message answered this card. Ask the agent again.")


class BrowserLoginWindowGoneError(BrowserApiError):
    status_code = 410

    def __init__(self) -> None:
        super().__init__("This login window is no longer open.")


class BrowserVncError(DruksError):
    # A malformed VNC handshake on the bridge — the socket closes, no HTTP body.
    ...
