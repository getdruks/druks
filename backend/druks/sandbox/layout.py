# Where the helper scripts and the workspace live on a sandbox host. Each path starts at
# the SSH user's home. A user that is not root, such as ``exedev`` on the standard
# exeuntu image, can make and own every folder there.


def get_remote_home(ssh_username: str) -> str:
    return "/root" if ssh_username == "root" else f"/home/{ssh_username}"


def get_helper_script_path(ssh_username: str) -> str:
    return f"{get_remote_home(ssh_username)}/druks-sandbox"


def get_rig_bind_script_path(ssh_username: str) -> str:
    return f"{get_remote_home(ssh_username)}/druks-rig-bind"


def get_work_root(ssh_username: str, folder: str = "") -> str:
    """Where an agent works. In a box that agents share, ``folder`` names the folder of one
    agent, and each agent works in its own."""
    work_root = f"{get_remote_home(ssh_username)}/work"
    if folder:
        return f"{work_root}/agents/{folder}"
    return work_root


def get_repo_root(ssh_username: str, folder: str = "") -> str:
    """The checkout of the repository. With no ``folder`` in a box that agents share, it is
    the one clone, and the checkout of each agent comes from it."""
    return f"{get_work_root(ssh_username, folder)}/repo"


def get_runs_root(ssh_username: str) -> str:
    return f"{get_work_root(ssh_username)}/runs"


def get_related_root(ssh_username: str) -> str:
    return f"{get_work_root(ssh_username)}/related"


def get_files_root(ssh_username: str, folder: str = "") -> str:
    return f"{get_work_root(ssh_username, folder)}/.druks-files"
