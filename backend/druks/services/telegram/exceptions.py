from druks.exceptions import DruksError


class TelegramError(DruksError):
    """Telegram did not accept a request, or Druks could not reach Telegram. The message
    names the method of the Bot API, and Telegram's status and description. It never quotes
    the URL of the request, which holds the token of the bot."""
