"""Start ``ProposeLesson`` on a conversation now, instead of 30 minutes after its last
message as Druks does, and print the run's id. It runs in the Python of the Druks under
test, which the scenarios pipe it into: ``python - <conversation_id> <until_message_id>``.
The start names no account, as Druks's does not: a review is background work of the
platform, so it runs as the default account, on the shared defaults."""

import asyncio
import sys

import druks.settings

druks.settings.configure_settings(druks.settings.load_settings())

from druks.apps.loader import load_installed_apps  # noqa: E402

load_installed_apps()

from druks.chat.workflows import ProposeLesson  # noqa: E402


async def main(conversation_id: str, until_message_id: str) -> None:
    run_id = await ProposeLesson.start(
        subject=None,
        conversation_id=conversation_id,
        until_message_id=until_message_id,
    )
    print(run_id)


asyncio.run(main(*sys.argv[1:3]))
