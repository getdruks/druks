"""The refusals of what only core has. Core code calls them, and they do nothing in web."""

from .exceptions import NotInAppServerError
from .runs.replay import get_app_server_call


def check_runs_are_available() -> None:
    """Refuse a read of the runs in the app server. Only core has them."""
    if get_app_server_call():
        raise NotInAppServerError(
            "The app server has no runs, so get_status(), get_statuses() and list_open() do not "
            "work there. A page shows a status with ui.SubjectStatus."
        )


def check_accounts_are_available(function_name: str) -> None:
    """Refuse ``function_name`` in the app server, because it needs each account or each sign-in of
    core. The app server has copies of those that core named, so its answer could be wrong."""
    if get_app_server_call():
        raise NotInAppServerError(
            f"The app server has only the accounts and the sign-ins that a request names, so "
            f"{function_name} does not work there. Account.get_current() works, and so does a "
            "read of the user or the sign-in that a row holds."
        )


def check_file_contents_are_available() -> None:
    """Refuse to store, read or delete a file in the app server. Only core has the contents."""
    if get_app_server_call():
        raise NotInAppServerError(
            "The app server has no content of a file, so File.save(), File.delete() and a read of "
            "a stored file do not work there. Let an instruction give the file as its output, "
            "and pass a stored file to an instruction."
        )
