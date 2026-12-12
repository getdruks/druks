from sqlalchemy.orm import defer

from druks.browser.constants import SESSION_SIGNED_OUT_SIGNAL
from druks.browser.models import StoredBrowserSession
from druks.db import db_session
from druks.signals import subscribe


@subscribe(SESSION_SIGNED_OUT_SIGNAL)
async def signed_out_session_goes_stale(*, profile_id: str, **_: object) -> None:
    # A borrow bounced and the run failed; the stored login is dead, so the
    # profile that the borrow used goes stale — the pane shows it and refuses
    # borrows until a re-login. An anonymous borrow has no profile: the run still
    # fails, and nothing goes stale. A deleted profile stays as it is.
    if profile_id:
        profile = await db_session().get(
            StoredBrowserSession, profile_id, options=[defer(StoredBrowserSession.payload)]
        )
        if profile.is_active:
            await profile.mark_stale()
