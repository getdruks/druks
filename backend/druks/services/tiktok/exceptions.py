from druks.exceptions import DruksError


class TiktokError(DruksError):
    """TikTok refused a request. The message holds TikTok's reason."""
