from datetime import timedelta

# OAuth connect + mint plumbing shared by every OauthClient consumer. Pending
# connect state (the PKCE verifier plus the begun flow's client identity)
# lives in Redis for its short TTL, single-use.
OAUTH_CONNECT_STATE_TTL_SECONDS = 600

# Mint's mutual exclusion: a rotating grant tolerates exactly one refresher.
# Losers poll the vault on the interval for about one token-endpoint round
# trip, then fail loudly.
OAUTH_MINT_WAIT_INTERVAL_SECONDS = 0.2
OAUTH_MINT_WAIT_ATTEMPTS = 150

# How long Druks keeps what a service read from its provider before it reads it again.
SERVICE_FACTS_TTL = timedelta(days=1)
# After a read of a row's facts fails, the calls on that row read nothing for this long. A
# provider that is down or slow then holds one call, not each call.
SERVICE_FACTS_BACKOFF_KEY = "services:facts:backoff:{secret}"
SERVICE_FACTS_BACKOFF_SECONDS = 600
# What an agent call is told of the facts: the whole block, and each fact's line within it.
SERVICE_FACTS_CHARS = 2000
SERVICE_FACT_LINE_CHARS = 400
