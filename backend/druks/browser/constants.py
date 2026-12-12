MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
PAYLOAD_WARNING_BYTES = 200 * 1024 * 1024

SITE_MAX_LENGTH = 255

SESSION_LAUNCH_TIMEOUT_SECONDS = 45
SESSION_EXPORT_TIMEOUT_SECONDS = 5 * 60
CDP_CONNECT_TIMEOUT_SECONDS = 30
# PinchTab gives a page 60 seconds to load; a request waits longer than that.
PINCHTAB_REQUEST_TIMEOUT_SECONDS = 90
PINCHTAB_PORT = 9867
# An agent call's browser keeps only this Redis record, under the call's key:
# the box, the bridge's token, and the tab. The tools refuse the key once the
# record is gone.
AGENT_BROWSER_KEY_PREFIX = "agent_browser:"
# A Chat browser ends this long after its last tool call: its Redis keys lapse.
CHAT_BROWSER_IDLE_SECONDS = 15 * 60
# The lease of its box is one minute longer, so a record never names a reaped box.
CHAT_BROWSER_LEASE_SECONDS = CHAT_BROWSER_IDLE_SECONDS + 60
# The tool that opens a page. In a chat, its last call in a reply decides the reply's
# browser card.
NAVIGATE_TOOL = "browser_navigate"
# The tools an agent call's key allows: the browser routes' operation ids.
BROWSER_TOOLS = (
    NAVIGATE_TOOL,
    "browser_evaluate",
    "browser_snapshot",
    "browser_text",
    "browser_action",
)

# A login window keeps only this Redis record; if the operator walks away it
# lapses and the container's own lease reaps the browser — nothing sweeps.
LOGIN_WINDOW_TTL_SECONDS = 30 * 60
LOGIN_WINDOW_KEY_PREFIX = "browser_login_window:"

VNC_PORT = 5900
SCREEN_CHUNK_BYTES = 64 * 1024

# The fatal a bounced borrow announces; a subscriber marks the profile it used stale.
SESSION_SIGNED_OUT_SIGNAL = "browser.session_signed_out"

# What the agent does in a chat with no card. An installation with urls.endpoint gives
# the agent a link to Settings. One with none names the place.
SETTINGS_LINK_MESSAGE = (
    "Give the person this link {purpose}: {link}. Then end your turn. The person asks again "
    "after they {action}."
)
SETTINGS_PLACE_MESSAGE = (
    "Tell the person to open Settings → Connections → Browser {purpose}. Then end your turn. "
    "The person asks again after they {action}."
)
# Added to the answer of browser_navigate when the chat's browser for the site is read only.
READ_ONLY_MESSAGE = (
    "This login is read only: the browser drops every request that is not a GET, "
    "so a form, a submit or a post does nothing. You can read the site but not act on it. "
    "Before you try to act, tell the person. The owner of this login can turn Read only off "
    "in Settings → Connections → Browser."
)
# What the agent does in a chat whose replies show the browser card, with the card's
# button and what the person does with it.
CARD_MESSAGE = (
    "Druks shows the person a card under your reply, with {button}. Say in one line what you "
    "need the login for. Then end your turn. Druks gives the turn back to you after the "
    "person {action}."
)
# A Chat turn's answers of browser_sign_in, and the notification to the owner of a
# shared profile that an agent found signed out.
SIGNED_OUT_OWN_MESSAGE = (
    "The login for {site} is now marked signed out, and its browser is closed. {ending}"
)
SIGNED_OUT_OWN_CARD_MESSAGE = (
    "The login for {site} is now marked signed out, and its browser is closed. "
    + CARD_MESSAGE.format(button="Sign in", action="signs in")
)
SIGNED_OUT_SHARED_MESSAGE = (
    "The shared login for {site} is signed out, and its browser is closed. Its owner gets a "
    "notification. {ending}"
)
SIGNED_OUT_REASON = "browser.shared_login_signed_out"
SIGNED_OUT_NOTIFICATION = (
    "An agent of another person found your shared login for {site} signed out. Check it with "
    "Reconnect in Settings → Connections → Browser."
)
