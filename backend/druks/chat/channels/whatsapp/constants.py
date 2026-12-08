from druks.secrets.datastructures import Audience

WAHA_AUDIENCE = Audience.service("waha")
# These engines name a message by its chat. WEBJS names a message that the phone sent
# by the account's own number, so Druks cannot find its chat.
SUPPORTED_ENGINES = ("NOWEB", "GOWS")
# How much of a group the agent reads.
THREAD_MESSAGES = 200
# A test phone with its country code, as get_phone writes a phone number.
TEST_PHONE_PATTERN = r"^\+\d{7,15}$"
