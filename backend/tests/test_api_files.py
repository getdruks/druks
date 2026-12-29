import hashlib
import hmac
import struct
from datetime import timedelta
from io import BytesIO

import pytest
from conftest import IDENTITY_HEADER, header_app, header_client
from druks.accounts.models import Account
from druks.chat.models import Conversation
from druks.core.models import uuid7_str
from druks.files import File
from druks.files.models import FileRecord
from druks.files.storage import get_file_storage, reap_deleted_file_bytes
from druks.models import Base
from druks.settings import get_settings
from druks.testing import asgi_client, configure_app_for_test, make_settings
from PIL import Image

pytestmark = pytest.mark.usefixtures("tmp_data_dir")


async def _seed_file(druks_db, *, name: str, content_type: str, content: bytes) -> FileRecord:
    record = FileRecord(
        id=uuid7_str(),
        name=name,
        size=len(content),
        content_type=content_type,
        sha256=hashlib.sha256(content).hexdigest(),
        app="field_notes",
        uploaded_by=None,
    )
    druks_db.add(record)
    await druks_db.flush()
    storage = get_file_storage()
    storage.root.mkdir(parents=True, exist_ok=True)
    storage.path(record.id).write_bytes(content)
    return record


async def test_file_route_is_identity_gated(druks_db, tmp_path):
    """The files route rejects a request with no resolved operator identity."""
    api = configure_app_for_test(
        settings=make_settings(
            tmp_path,
            identity={"mode": "header", "header": "X-Identity"},
        ),
        authenticated=False,
    )

    async with asgi_client(api) as client:
        response = await client.get("/api/files/missing")

    assert response.status_code == 401


@pytest.fixture
async def signed_files(druks_db, tmp_path):
    api = header_app(tmp_path, urls={"webhook_host": "files.example.com"})
    async with asgi_client(api) as client:
        yield client


@pytest.fixture
async def video(signed_files):
    return await File.create(
        name="clip.mp4",
        content_type="video/mp4",
        content=b"0123456789",
        app="field_notes",
        uploaded_by=None,
    )


async def test_a_signed_link_serves_a_video_range_without_an_account(signed_files, video):
    url = video.get_signed_url()
    assert url.startswith(f"https://files.example.com/_external/files/{video.id}?")

    response = await signed_files.get(url, headers={"Range": "bytes=3-6"})

    assert response.status_code == 206
    assert response.headers["content-type"] == "video/mp4"
    assert response.headers["content-range"] == "bytes 3-6/10"
    assert response.content == b"3456"


async def test_a_signed_link_ends_after_one_hour(signed_files, video, monkeypatch):
    now = Base.utc_now()
    monkeypatch.setattr(Base, "utc_now", lambda: now)
    url = video.get_signed_url()

    now += timedelta(minutes=59, seconds=59)
    assert (await signed_files.get(url)).content == b"0123456789"
    now += timedelta(seconds=1)
    assert (await signed_files.get(url)).status_code == 404


async def test_a_signature_covers_only_one_file(signed_files, video):
    other = await File.create(
        name="other.mp4",
        content_type="video/mp4",
        content=b"private",
        app="field_notes",
        uploaded_by=None,
    )
    url = video.get_signed_url().replace(video.id, other.id)

    assert (await signed_files.get(url)).status_code == 404


async def test_a_digest_under_the_key_of_the_secrets_opens_no_file(signed_files, video):
    expires = int((Base.utc_now() + timedelta(minutes=5)).timestamp())
    key = get_settings().secrets_key.get_secret_value().encode()
    digest = hmac.new(key, f"{video.id}:{expires}".encode(), hashlib.sha256).hexdigest()
    url = f"/_external/files/{video.id}?expires={expires}&signature={digest}"

    assert (await signed_files.get(url)).status_code == 404
    assert (await signed_files.get(video.get_signed_url())).status_code == 200


async def test_a_signature_covers_the_expiry(signed_files, video):
    url = video.get_signed_url().replace("expires=", "expires=9")

    assert (await signed_files.get(url)).status_code == 404


async def test_a_signed_link_does_not_open_a_deleted_file(signed_files, video):
    url = video.get_signed_url()
    await video.delete()

    assert (await signed_files.get(url)).status_code == 404


async def test_file_route_serves_inline_safe_content_with_revalidation(druks_db, druks_client):
    """Safe content serves inline with nosniff and a revalidating SHA-256 ETag."""
    record = await _seed_file(
        druks_db,
        name="screen.png",
        content_type="image/png",
        content=b"png",
    )

    response = await druks_client.get(f"/api/files/{record.id}")

    assert response.status_code == 200
    assert response.content == b"png"
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"].startswith("inline;")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["etag"] == f'"{record.sha256}"'

    unchanged = await druks_client.get(
        f"/api/files/{record.id}",
        headers={"If-None-Match": response.headers["etag"]},
    )
    assert unchanged.status_code == 304


async def test_file_route_forces_active_content_to_download(druks_db, druks_client):
    """Active same-origin content is always an attachment."""
    record = await _seed_file(
        druks_db,
        name="report.html",
        content_type="text/html",
        content=b"<script>alert(1)</script>",
    )

    response = await druks_client.get(f"/api/files/{record.id}")

    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_file_route_checks_deletion_before_etag(druks_db, druks_client):
    """A matching stale ETag cannot turn a deleted file into a 304."""
    record = await _seed_file(
        druks_db,
        name="report.txt",
        content_type="text/plain",
        content=b"report",
    )
    response = await druks_client.get(f"/api/files/{record.id}")
    record.deleted_at = Base.utc_now()
    await druks_db.flush()

    deleted = await druks_client.get(
        f"/api/files/{record.id}",
        headers={"If-None-Match": response.headers["etag"]},
    )

    assert deleted.status_code == 404


async def test_file_route_returns_404_when_bytes_are_missing(druks_db, druks_client):
    """A crash-window row whose bytes are absent serves as not found."""
    record = await _seed_file(
        druks_db,
        name="missing.txt",
        content_type="text/plain",
        content=b"missing",
    )
    get_file_storage().delete(record.id)

    response = await druks_client.get(f"/api/files/{record.id}")

    assert response.status_code == 404


@pytest.mark.parametrize("holder", ["message", "session"])
async def test_only_who_sees_a_chat_opens_its_files(druks_db, tmp_path, holder: str):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    admin.role = "admin"
    record = await _seed_file(
        druks_db, name="notes.txt", content_type="text/plain", content=b"notes"
    )
    record.app = "chat"
    conversation = await Conversation.create(druks_db, account_id=owner.id)
    file = File(id=record.id)
    if holder == "message":
        await conversation.create_message(druks_db, "Read this", file=file)
    else:
        await conversation.set_session_file(druks_db, file)
    await druks_db.flush()

    with header_client(tmp_path) as client:
        opened = {
            account.username: client.get(
                f"/api/files/{record.id}", headers={IDENTITY_HEADER: account.username}
            ).status_code
            for account in (owner, admin)
        }

    assert opened == {owner.username: 200, admin.username: 404}


@pytest.fixture
def picture():
    content = BytesIO()
    Image.new("RGB", (440, 220), "blue").save(content, format="PNG")
    return content.getvalue()


async def test_the_first_request_makes_the_small_copy_of_a_picture(druks_client, picture):
    file = await File.create(
        name="logo.png",
        content_type="image/png",
        content=picture,
        app="field_notes",
        uploaded_by=None,
    )
    path = get_file_storage().thumbnail_path(file.id)
    assert not path.exists()

    response = await druks_client.get(f"{file.url}/thumbnail")

    assert path.is_file()
    assert response.headers["content-type"] == "image/png"
    with Image.open(BytesIO(response.content)) as thumbnail:
        assert thumbnail.size == (88, 44)


async def test_a_picture_that_pillow_cannot_read_stays_with_no_small_copy(
    druks_client, picture, monkeypatch
):
    def read_exif(image):
        raise struct.error("unpack requires a buffer of 2 bytes")

    monkeypatch.setattr("druks.files.storage.ImageOps.exif_transpose", read_exif)

    file = await File.create(
        name="logo.png",
        content_type="image/png",
        content=picture,
        app="field_notes",
        uploaded_by=None,
    )

    response = await druks_client.get(f"{file.url}/thumbnail")

    storage = get_file_storage()
    assert response.status_code == 404
    assert storage.open(file.id) == picture
    assert not storage.thumbnail_path(file.id).exists()


async def test_a_picture_whose_small_copy_cannot_be_written_stays_with_no_part_of_one(
    druks_client, picture, monkeypatch
):
    def write_a_part(image, path, format):
        path.write_bytes(b"part")
        raise OSError("No space left on device")

    monkeypatch.setattr(Image.Image, "save", write_a_part)

    file = await File.create(
        name="logo.png",
        content_type="image/png",
        content=picture,
        app="field_notes",
        uploaded_by=None,
    )

    response = await druks_client.get(f"{file.url}/thumbnail")

    storage = get_file_storage()
    assert response.status_code == 404
    assert storage.open(file.id) == picture
    assert not storage.thumbnail_path(file.id).exists()


async def test_a_text_file_has_no_thumbnail(druks_client):
    file = await File.create(
        name="note.txt",
        content_type="text/plain",
        content=b"Notes",
        app="field_notes",
        uploaded_by=None,
    )

    assert not get_file_storage().thumbnail_path(file.id).exists()
    assert (await druks_client.get(f"{file.url}/thumbnail")).status_code == 404


async def test_only_the_owner_can_open_a_chat_thumbnail(druks_db, tmp_path, picture):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    file = await File.create(
        name="logo.png", content_type="image/png", content=picture, app="chat", uploaded_by=owner.id
    )
    conversation = await Conversation.create(druks_db, account_id=owner.id)
    await conversation.set_session_file(druks_db, file)
    await druks_db.flush()

    with header_client(tmp_path) as client:
        for account, status in [(owner, 200), (other, 404)]:
            response = client.get(
                f"{file.url}/thumbnail", headers={IDENTITY_HEADER: account.username}
            )
            assert response.status_code == status


async def test_deletion_hides_the_thumbnail_until_the_reaper_removes_it(
    druks_db, druks_client, picture
):
    file = await File.create(
        name="logo.png",
        content_type="image/png",
        content=picture,
        app="field_notes",
        uploaded_by=None,
    )
    await druks_client.get(f"{file.url}/thumbnail")
    path = get_file_storage().thumbnail_path(file.id)
    assert path.is_file()
    await file.delete()

    assert (await druks_client.get(f"{file.url}/thumbnail")).status_code == 404
    record = await druks_db.get(FileRecord, file.id)
    record.deleted_at = Base.utc_now() - timedelta(days=2)
    await druks_db.flush()
    await reap_deleted_file_bytes(druks_db)
    assert not path.exists()
