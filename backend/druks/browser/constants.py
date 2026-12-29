import re

SITE_MAX_LENGTH = 255
# A bare host: labels of letters, digits and hyphens, with at least one dot. The last
# label starts with a letter, so an address of numbers is no site: a site also serves
# its subdomains, and an address has none.
SITE_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z](?:[a-z0-9-]*[a-z0-9])?$")

SESSION_LAUNCH_TIMEOUT_SECONDS = 45
SESSION_EXPORT_TIMEOUT_SECONDS = 5 * 60
CDP_CONNECT_TIMEOUT_SECONDS = 30
# PinchTab gives a page 60 seconds to load; a request waits longer than that.
PINCHTAB_REQUEST_TIMEOUT_SECONDS = 90
PINCHTAB_PORT = 9867
# A step waits this long at most for its screen recording.
RECORDER_TIMEOUT_SECONDS = 20
# Druks deletes a recording this long after its last step.
RECORDING_DAYS = 7
RECORDINGS_LISTED = 100
# The player waits no longer than this between two entries, so nobody watches a still page.
MAX_PLAYED_GAP_SECONDS = 3
# An agent call's browser keeps its state only in this Redis record, under the call's
# key. The tools refuse the key once the record is deleted.
AGENT_BROWSER_KEY_PREFIX = "agent_browser:"
# The browser of a chat ends this long after its last tool call: its Redis key lapses.
CHAT_BROWSER_IDLE_SECONDS = 15 * 60
# The lease of its box is one minute longer, so a record never names a reaped box.
CHAT_BROWSER_LEASE_SECONDS = CHAT_BROWSER_IDLE_SECONDS + 60
# The tool that opens a page, and the tool that asks for a sign-in to the site of a page.
# In a chat, the last call in a reply decides the reply's browser card: of the second
# tool, or else of the first.
NAVIGATE_TOOL = "browser_navigate"
SIGN_IN_TOOL = "browser_sign_in"
# The tools an agent call's key allows: the browser routes' operation ids.
BROWSER_TOOLS = (
    NAVIGATE_TOOL,
    "browser_evaluate",
    "browser_snapshot",
    "browser_text",
    "browser_action",
)

# A step names its element, and a page can give one a whole text as its name.
ELEMENT_NAME_MAX_LENGTH = 80
# The keys that a recording names. Any other key can be a letter of a password.
NAMED_KEYS = ("Enter", "Tab", "Escape", "Backspace", "ArrowUp", "ArrowDown")

# A login window keeps only this Redis record. It lapses 30 minutes after the window
# opens. The lease of the window's box ends one minute later, so Drukbox reaps the box
# then, and a record never names a reaped box.
LOGIN_WINDOW_TTL_SECONDS = 30 * 60
LOGIN_WINDOW_LEASE_SECONDS = LOGIN_WINDOW_TTL_SECONDS + 60
LOGIN_WINDOW_KEY_PREFIX = "browser_login_window:"

VNC_PORT = 5900
SCREEN_CHUNK_BYTES = 64 * 1024

# The fatal a bounced borrow announces; a subscriber marks the profile it used stale.
SESSION_SIGNED_OUT_SIGNAL = "browser.session_signed_out"

# Added to the answer of browser_navigate when the profile for the site of the page is
# read only.
READ_ONLY_MESSAGE = (
    "This browser profile is read only: the browser drops every request to this site that "
    "is not a GET, so a form, a submit or a post does nothing. You can read the site but "
    "not act on it. "
    "When the task needs an action on the site, do not try it. Say that the profile is read "
    "only. Read only is a switch of the profile in Browsers. The person turns it off on a "
    "profile of their own, and an admin on a shared one."
)
# Added to the answer of browser_navigate in a step whose instruction sets its browser
# to read only.
READ_ONLY_STEP_MESSAGE = (
    "The browser of this step is read only: it drops every request that is not a GET, so a "
    "form, a submit or a post does nothing. You can read each site but not act on it. "
    "When the task needs an action on a site, do not try it. Say that the workflow set the "
    "browser of this step to read only."
)
# In DRUKS_BROWSER_SITE, the launcher reads this as each host, as PinchTab does.
EACH_HOST = "*"
# The end of the key of the browser that holds the shared logins, beside the first
# browser of a chat or of a step.
SHARED_BROWSER_SUFFIX = ":shared"
# Added to the answer of browser_navigate when the profile for the site of the page is
# not read only, and the browser holds a read-only login for a site with the same parent
# domain. A cookie of that domain makes its requests read only too.
READ_ONLY_NEIGHBOR_MESSAGE = (
    "The browser holds the login of the browser profile for {site}, which is read only, "
    "and {site} has a domain in common with this site. So the browser can drop every "
    "request to this site that is not a GET. When an action on this site does nothing, do "
    "not try it again. Say that the profile for {site} is read only. Read only is a switch "
    "of the profile in Browsers."
)
# Added to the answer of browser_navigate when nobody is signed in to the profile for
# the site. The page then opens with no profile.
NOT_SIGNED_IN_MESSAGE = (
    "Nobody is signed in to the browser profile for {site}, so the page opened with nobody "
    "signed in. When the task needs a sign-in, call browser_sign_in. It asks the person to "
    "sign in."
)
# What the agent does when its reply shows the browser card, with the card's button and
# what the person does with it.
CARD_MESSAGE = (
    "Druks shows the person a card under your reply, with {button}. Say in one line what you "
    "need the browser profile for. Then end your turn. Druks gives the turn back to you after "
    "the person {action}."
)
# A channel draws no card. The web chat shows the same chat with the card, so the agent
# sends the person there first. An installation with urls.endpoint gives the agent a link.
CHANNEL_LINK_MESSAGE = (
    "This channel shows no card, and the web chat does. Give the person this link to this "
    "chat: {link}. "
)
CHANNEL_PLACE_MESSAGE = (
    "This channel shows no card, and the web chat does. Tell the person to open this chat in "
    "Druks. "
)
# A person allows the agent of one chat on a profile. The permission ends after this long.
PERMISSION_DAYS = 30
# The answers of browser_sign_in, and the notification to the admins about a shared
# profile that an agent found signed out.
NO_PROFILE_MESSAGE = "The person has no browser profile for {site}. {ending}"
# The answer in a step of a workflow that no person stands behind.
NO_PERSON_MESSAGE = (
    "No person stands behind this workflow, so Druks can ask nobody to sign in. Do the "
    "task without the sign-in, or say in your answer that the site needs one."
)
HAS_PROFILE_MESSAGE = (
    "The person has a browser profile for {site}, and the page did not open with it. Open "
    "the page again with browser_navigate."
)
SIGNED_OUT_OWN_MESSAGE = "The browser profile for {site} is now marked signed out. {ending}"
SIGNED_OUT_SHARED_MESSAGE = (
    "The shared browser profile for {site} is signed out. The admins get a notification. "
    "Tell the person that an admin signs in to it again, or that "
    "the person makes a profile of their own for {site} in Browsers. Then end your turn."
)
# The same in a step of a workflow. Druks asks no person there, so the agent goes on.
SIGNED_OUT_SHARED_STEP_MESSAGE = (
    "The shared browser profile for {site} is signed out. The admins get a notification. "
    "Druks asks no person now, and the step does not start again. Do the task without the "
    "sign-in, or say in your answer that the site needs one."
)
SIGNED_OUT_NOTIFICATION = (
    "An agent found the shared browser profile for {site} signed out. Log in to it again."
)
# The admins get one notification for a shared profile in this time, however many agents
# find it signed out. The key of the profile in Redis keeps the time, until a person
# signs in to the profile again.
SIGNED_OUT_NOTICE_KEY_PREFIX = "browser_profile_signed_out:"
SIGNED_OUT_NOTICE_SECONDS = 24 * 60 * 60
