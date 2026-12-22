from druks.exceptions import PermissionDenied


class AppAccessDenied(PermissionDenied):
    """An account cannot use an app. The message says who can change that."""

    def __init__(self, username: str, app: str) -> None:
        super().__init__(
            f"{username} cannot use the app {app}. Ask an admin to add {username} to a team "
            "that lists the app."
        )
