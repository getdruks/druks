import re
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.browser.models import BrowserEntry
from druks.catalog import Catalog
from druks.chat.channels.constants import IMAGE_CONTENT_TYPES, TRUNCATION_MARKER
from druks.chat.models import Conversation
from druks.files import File
from druks.files.constants import FILE_URL_PREFIX
from druks.files.models import FileRecord
from druks.settings import get_settings
from druks.ui.blocks import iter_parts

# A line that opens or closes a code fence: its indent, three or more backticks or
# tildes, then the rest.
_FENCE = re.compile(r"(\s*)(`{3,}|~{3,})(.*)")


def cut_markdown(text: str, limit: int) -> str:
    """Keep whole lines that fit and close any open fence before the marker.
    If the first line is too long, keep its start unless it opens a fence."""
    if len(text) <= limit:
        return text
    room = limit - len(TRUNCATION_MARKER)
    lines: list[str] = []
    # Each line except the first has a newline before it.
    size = -1
    open_fence = ""
    for line in text.split("\n"):
        fence_after = open_fence
        if match := _FENCE.match(line):
            indent, fence, rest = match.groups()
            if open_fence:
                if fence.startswith(open_fence.lstrip()) and not rest.strip():
                    fence_after = ""
            # Backticks with another backtick after them on the line are inline code.
            elif fence[0] == "~" or "`" not in rest:
                # The closer takes the opener's indent. A fence in a list item then closes in it.
                fence_after = indent + fence
        closer = f"\n{fence_after}" if fence_after else ""
        if size + 1 + len(line) + len(closer) > room:
            break
        lines.append(line)
        size += 1 + len(line)
        open_fence = fence_after
    if lines:
        kept_text = "\n".join(lines).rstrip("\n")
        return kept_text + (f"\n{open_fence}" if open_fence else "") + TRUNCATION_MARKER
    # The loop stopped at the first line. ``closer`` then says whether that line opens a fence.
    if closer:
        return TRUNCATION_MARKER
    return text[:room] + TRUNCATION_MARKER


def is_druks_page(address: str) -> bool:
    """Whether ``address`` opens a page of this installation. The link of a message can open
    another site, when a gate waits for an answer that a person gives there."""
    endpoint = get_settings().urls.endpoint.rstrip("/")
    return bool(endpoint) and address.startswith(f"{endpoint}/")


async def get_image_files(
    session: AsyncSession, blocks: Sequence[ui.Block], account: Account, *, limit: int
) -> dict[str, FileRecord]:
    """The image files that the account can share with everyone in the chat."""
    # An image names a Druks file by the address of the file, alone or after the endpoint.
    endpoint = get_settings().urls.endpoint.rstrip("/")
    files = {}
    catalog = await Catalog.current(session)
    for image in iter_parts(blocks, ui.Image):
        path = image.url.removeprefix(endpoint)
        if path.startswith(FILE_URL_PREFIX):
            record = await session.get(FileRecord, path.removeprefix(FILE_URL_PREFIX))
            if (
                record
                and not record.deleted_at
                and record.content_type in IMAGE_CONTENT_TYPES
                and record.size <= limit
                and (app := catalog.apps.get(record.app))
                and await account.can_use_app(app)
                and (
                    not (conversation := await Conversation.get_for_file(session, record.id))
                    or await Conversation.get_for_account(session, conversation.id, account)
                )
                # Everyone in the channel sees an upload. A recording's screenshot stays
                # a link, so Druks checks each person who opens it.
                and not await session.scalar(
                    select(BrowserEntry.id).where(BrowserEntry.screenshot == File(id=record.id))
                )
            ):
                files[image.url] = record
    return files
