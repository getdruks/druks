import os
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.files.constants import REAPER_GRACE_PERIOD
from druks.files.models import FileRecord
from druks.models import Base
from druks.settings import get_settings

# In pixels: twice the size at which a list draws it, so that it is sharp on a dense screen.
_THUMBNAIL_SIZE = (88, 88)


class LocalFileStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def new_temp(self, file_id: str) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - REAPER_GRACE_PERIOD.total_seconds()
        for path in self.root.glob(".*.tmp"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except FileNotFoundError:
                pass
        descriptor, name = tempfile.mkstemp(prefix=f".{file_id}.", suffix=".tmp", dir=self.root)
        os.close(descriptor)
        return Path(name)

    def save(self, source: Path, record: FileRecord) -> None:
        """Store the bytes of ``record``. A picture also gets a small copy, which a list
        shows in place of the whole file."""
        destination = self.path(record.id)
        source.replace(destination)
        if record.content_type.startswith("image/"):
            try:
                with Image.open(destination) as picture:
                    picture.thumbnail(_THUMBNAIL_SIZE)
                    thumbnail = ImageOps.exif_transpose(picture).convert("RGBA")
                # The small copy keeps no metadata of the picture.
                thumbnail.info.clear()
                thumbnail.save(self.thumbnail_path(record.id), format="PNG")
            except Exception:  # noqa: BLE001 — Pillow has many errors for a file it cannot read
                # The file then has no small copy, and no part of one.
                self.thumbnail_path(record.id).unlink(missing_ok=True)

    def open(self, file_id: str) -> bytes:
        return self.path(file_id).read_bytes()

    def delete(self, file_id: str) -> None:
        self.path(file_id).unlink(missing_ok=True)
        self.thumbnail_path(file_id).unlink(missing_ok=True)

    def thumbnail_path(self, file_id: str) -> Path:
        """Where the small copy of the picture ``file_id`` is. A file that is no picture
        has none."""
        return self.root / f"{file_id}.png"

    def discard(self, path: Path) -> None:
        path.unlink(missing_ok=True)

    def path(self, file_id: str) -> Path:
        return self.root / file_id


def get_file_storage() -> LocalFileStorage:
    return LocalFileStorage(get_settings().files_dir)


async def reap_deleted_file_bytes(session: AsyncSession) -> int:
    cutoff = Base.utc_now() - REAPER_GRACE_PERIOD
    reaped = list(
        await session.scalars(select(FileRecord.id).where(FileRecord.deleted_at <= cutoff))
    )
    storage = get_file_storage()
    for file_id in reaped:
        storage.delete(file_id)
    return len(reaped)
