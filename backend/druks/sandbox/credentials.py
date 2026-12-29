from typing import TYPE_CHECKING

from druks.locks import lock

from .datastructures import Credentials
from .layout import get_remote_home

if TYPE_CHECKING:
    from .host import Host


async def push(host: "Host", credentials: Credentials) -> None:
    """Write the home files of a call before its CLI runs. In a box that agents share, the
    first call writes the files that the agents have in common, and each later call leaves
    them as they are. A call that starts then changes no file that an agent reads. The
    copy of the session that the call continues goes to the box each time."""
    home = get_remote_home(host.ssh_username)
    if host.shared_lock:
        marker = f"{home}/.druks/home-ready"
        # Two calls that start together wait here, so only one of them writes.
        async with lock(host.shared_lock):
            if (await host.exec(["test", "-e", marker], timeout=10.0)).returncode:
                for entry in credentials.home:
                    await entry.push(host, home)
                await host.exec(["mkdir", "-p", f"{home}/.druks"], timeout=10.0)
                await host.exec(["touch", marker], timeout=10.0)
    else:
        for entry in credentials.home:
            await entry.push(host, home)
    if credentials.continued_session:
        await credentials.continued_session.push(host, home)
