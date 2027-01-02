from druks.exceptions import DruksError


class NotificationError(DruksError):
    pass


class UnknownTokenError(NotificationError):
    # The token is the respond capability handle — never echo it.
    def __init__(self):
        super().__init__("Unknown respond token.")


class InvalidChoiceError(NotificationError):
    pass


class AnswerNotAllowedError(NotificationError):
    pass


class AlreadyAcknowledgedError(NotificationError):
    def __init__(self):
        super().__init__("This notification was already acknowledged.")


class StaleRoundError(NotificationError):
    """The round of the question that a notification asks has ended. ``reason`` is why
    Druks cancelled the run at that question, when the run recorded it. A channel shows
    it in place of the buttons."""

    def __init__(self, reason: str = ""):
        super().__init__(
            reason or "The run has moved past the round this notification was sent for."
        )
        self.reason = reason


class DeliveryError(NotificationError):
    # The message lands in logs and stored failure reasons, so it carries only a
    # short reason.
    def __init__(self, reason: str):
        super().__init__(f"Delivery failed: {reason}.")


class ChannelUnavailableError(DeliveryError):
    """The channel takes no post until a person fixes it: the bot is not in the channel,
    or the channel is archived or gone."""


class BlocksRefusedError(DeliveryError):
    """The channel refuses the blocks of the message. The same message can still go as text."""


class ActionRefusedError(NotificationError):
    """An action of a notification did not run. The message says why, for the person who
    clicked its button."""


class MalformedButtonError(NotificationError):
    # A button action_id embeds the respond token, so the message never echoes
    # the input.
    def __init__(self):
        super().__init__("Malformed button action_id.")
