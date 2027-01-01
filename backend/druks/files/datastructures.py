import asyncio
import hashlib
import hmac
from collections.abc import AsyncIterable, AsyncIterator
from typing import TYPE_CHECKING, BinaryIO

from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

from druks.core.models import uuid7_str
from druks.db import db_session
from druks.files import constants
from druks.files.exceptions import FileTooLargeError, FileUnavailableError
from druks.files.models import FileRecord
from druks.files.storage import get_file_storage
from druks.models import Base
from druks.sandbox.layout import get_files_root
from druks.settings import get_settings

if TYPE_CHECKING:
    from druks.sandbox.host import Host

_FILE_PATH_DESCRIPTION = "Write the file in your workspace and report its path."


def get_url_signature(file_id: str, expires: int) -> str:
    """The signature of the link to the file ``file_id`` that ends at ``expires``."""
    # A key of its own. Druks shows the digest of a text that a person gives under the key
    # of the secrets, so that key would let the person sign a link.
    secrets_key = get_settings().secrets_key.get_secret_value().encode()
    key = hmac.new(constants.SIGNED_URL_KEY_SALT, secrets_key, hashlib.sha256).digest()
    return hmac.new(key, f"{file_id}:{expires}".encode(), hashlib.sha256).hexdigest()


def _check_file_contents_are_available() -> None:
    # The app server imports the workflows, which import this module.
    from druks.app_server.guards import check_file_contents_are_available  # noqa: PLC0415

    check_file_contents_are_available()


class File:
    """A file that Druks stores under its ``id``. An agent's output names a file by its
    ``path`` in the workspace. Druks then pulls the file off the box and stores it.
    A client gives a new file with its name, content type and content."""

    def __init__(
        self,
        *,
        id: str = "",
        path: str = "",
        name: str = "",
        size: int = 0,
        content_type: str = "",
        content: bytes | AsyncIterable[bytes] | None = None,
    ) -> None:
        self.id = id
        self.path = path
        self.name = name
        self.size = size
        self.content_type = content_type
        self._content = content

    @classmethod
    async def create(
        cls,
        *,
        name: str,
        content_type: str,
        content: bytes,
        app: str,
        uploaded_by: str | None,
    ) -> "File":
        file = cls(name=name, content_type=content_type, content=content)
        await file.save(app=app, uploaded_by=uploaded_by)
        return file

    async def save(self, *, app: str, uploaded_by: str | None = None) -> None:
        """Store the content of a new file for the app and give the file its id."""
        _check_file_contents_are_available()
        file_id = uuid7_str()
        storage = get_file_storage()
        temporary_file = storage.new_temp(file_id)
        try:
            size = 0
            digest = hashlib.sha256()
            with temporary_file.open("wb") as target:
                async for chunk in self.stream():
                    size += len(chunk)
                    if size > constants.MAX_FILE_BYTES:
                        raise FileTooLargeError(
                            f"{self.name} exceeds the cap of {constants.MAX_FILE_BYTES} bytes. "
                            "Pass a smaller file."
                        )
                    await asyncio.to_thread(target.write, chunk)
                    digest.update(chunk)
            record = FileRecord(
                id=file_id,
                name=self.name,
                size=size,
                content_type=self.content_type,
                sha256=digest.hexdigest(),
                app=app,
                uploaded_by=uploaded_by,
            )
            db_session().add(record)
            await db_session().flush()
            storage.save(temporary_file, file_id)
        except BaseException:
            storage.discard(temporary_file)
            storage.delete(file_id)
            raise
        self._hydrate(record)
        self._content = None

    @classmethod
    def _validate(cls, value: str, info: core_schema.ValidationInfo) -> "File":
        # When Druks validates a harness result, the caller's list collects every File
        # that the contract declares. Hydration thus never walks the output tree.
        file = cls(path=value)
        if info.context:
            info.context["workspace_files"].append(file)
        return file

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        return core_schema.with_info_after_validator_function(
            cls._validate,
            core_schema.str_schema(),
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda file: file.url,
                when_used="json",
            ),
            metadata={
                "pydantic_js_updates": {
                    "description": _FILE_PATH_DESCRIPTION,
                }
            },
        )

    @property
    def url(self) -> str:
        return f"{constants.FILE_URL_PREFIX}{self.id}"

    def get_signed_url(self) -> str:
        """A link that opens this file with no sign-in, for ``SIGNED_URL_LIFETIME``. A step
        gives it to a provider that reads the file from its address."""
        # The key of the app server is another one, so its signature would open nothing.
        _check_file_contents_are_available()
        base = get_settings().urls.webhook_base

        if not base:
            raise FileUnavailableError(
                "Druks has no public address. Set urls.webhook_host or urls.endpoint."
            )
        expires = int((Base.utc_now() + constants.SIGNED_URL_LIFETIME).timestamp())
        signature = get_url_signature(self.id, expires)
        path = f"{constants.SIGNED_FILE_URL_PREFIX}{self.id}"
        return f"{base}{path}?expires={expires}&signature={signature}"

    async def _open(self) -> BinaryIO:
        _check_file_contents_are_available()
        record = await db_session().get(FileRecord, self.id)
        if not record or record.deleted_at:
            raise FileUnavailableError(
                f"file {self.id} is deleted or does not exist. Pass a file that exists."
            )
        try:
            return get_file_storage().path(self.id).open("rb")
        except FileNotFoundError as error:
            raise FileUnavailableError(
                f"file {self.id} has no content in the storage. Store the file again."
            ) from error

    async def stream(self) -> AsyncIterator[bytes]:
        """Read the content in parts."""
        if self.id:
            with await self._open() as source:
                while chunk := await asyncio.to_thread(source.read, 64 * 1024):
                    yield chunk
        # ast-grep-ignore: rule-3 -- A client gives the content whole or in parts.
        elif isinstance(self._content, bytes):
            yield self._content
        elif self._content:
            async for chunk in self._content:
                yield chunk
        else:
            raise FileUnavailableError(f"{self.name} has no content. Give the file its content.")

    async def read_bytes(self) -> bytes:
        with await self._open() as source:
            return await asyncio.to_thread(source.read)

    async def upload(self, host: "Host", agent_call_id: str) -> str:
        """Put the file in the call's own directory on the box. Return its path there."""
        remote = f"{get_files_root(host.ssh_username)}/{agent_call_id}/{self.id}/{self.name}"
        await host.upload_file(local=get_file_storage().path(self.id), remote=remote)
        return remote

    async def delete(self) -> None:
        _check_file_contents_are_available()
        record = await db_session().get(FileRecord, self.id)
        if not record:
            raise FileUnavailableError(f"file {self.id} does not exist. Pass a file that exists.")
        if not record.deleted_at:
            record.deleted_at = Base.utc_now()
            await db_session().flush()

    def _hydrate(self, record: FileRecord) -> None:
        self.id = record.id
        self.path = ""
        self.name = record.name
        self.size = record.size
        self.content_type = record.content_type

    def __repr__(self) -> str:
        return f"File({self.id or self.path!r})"
