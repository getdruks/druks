# An unlinked person's link, and the message that it holds, stay valid this long.
LINK_TTL_SECONDS = 600
LINK_KEY = "chat:msteams:link:{token}"
# A person who stays unlinked gets the welcome again after this long.
WELCOME_TTL_SECONDS = 30 * 24 * 60 * 60
WELCOME_KEY = "chat:msteams:welcome:{user}"
LINK_MESSAGE = (
    "I answer your message after you connect your Microsoft account to Druks. "
    "Connect it here: {url}"
)
WELCOME_TEMPLATE = "chat/channels/msteams/welcome.md"
# A Teams message holds about 100 KB. A character takes 4 bytes at most.
MESSAGE_TEXT_LIMIT = 20_000
