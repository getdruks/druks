# OAuth connect + mint plumbing shared by every OauthClient consumer. Pending
# connect state (the PKCE verifier plus the begun flow's client identity)
# lives in Redis for its short TTL, single-use.
OAUTH_CONNECT_STATE_TTL_SECONDS = 600

# Mint's mutual exclusion: a rotating grant tolerates exactly one refresher.
# Losers poll the vault on the interval for about one token-endpoint round
# trip, then fail loudly.
OAUTH_MINT_WAIT_INTERVAL_SECONDS = 0.2
OAUTH_MINT_WAIT_ATTEMPTS = 150

SENT_MESSAGE_PREFIX = "druks:sent:"
# The ID must stay for each delivery of its event. TikTok sends a failed delivery again
# for up to 72 hours, and Meta for up to 36 hours.
SENT_MESSAGE_TTL_SECONDS = 7 * 24 * 60 * 60

# The most posts whose figures one poll of ``list_due_results`` reads.
RESULTS_PER_POLL = 10

STOPPED_PREFIX = "druks:service:stopped:"
SIGNED_OUT_MESSAGE = (
    "Your {title} account{login} signed out. {title} stopped it. "
    "Connect it again in Settings → Connections."
)
# What stops a sign-in, and a step or a poll that acts as a person, when the card of the
# service holds a key in place of the sign-in client.
NO_SIGN_IN_CLIENT = (
    "Nobody signs in to {title} on this Druks. Its connection holds no sign-in client. "
    "An admin adds one in Settings → Connections."
)
