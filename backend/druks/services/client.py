import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import ClassVar

import httpx

from druks.exceptions import DruksError
from druks.redis import get_client

from .constants import SENT_MESSAGE_PREFIX, SENT_MESSAGE_TTL_SECONDS
from .exceptions import ServiceConnectError, ServiceStoppedError

logger = logging.getLogger(__name__)


class ServiceClient:
    """The requests of the client of one service. A client names its provider in ``name`` and
    the error of a refusal in ``error``, and sets ``url`` and ``headers`` when it is made. It
    reads the provider's error body in ``get_error_message``.

    ``calls`` names each method that a file can name in ``call``. A Watcher file calls a
    method whose first argument is ``position``, and a step calls each other one. A file
    calls no other method."""

    name: str
    error: type[DruksError]
    url: str
    headers: dict[str, str]
    refused_status: int | None = None
    # The statuses that the provider answers a credential that cannot act with.
    stopped_statuses: ClassVar[tuple[int, ...]] = (401,)
    timeout = httpx.Timeout(30.0, connect=5.0)
    calls: ClassVar[tuple[str, ...]] = ()

    async def remember_sent(self, message_id: str) -> None:
        """Keep the ID of a message that a call of this client sent."""
        key = f"{SENT_MESSAGE_PREFIX}{self.name}:{message_id}"
        await get_client().set(key, "1", ex=SENT_MESSAGE_TTL_SECONDS)

    async def has_sent(self, message_id: str) -> bool:
        """Whether a call of this client sent the message ``message_id``. The client has
        the ID only after the provider answers the request that sent the message, and a
        provider can deliver the event of the message before that."""
        key = f"{SENT_MESSAGE_PREFIX}{self.name}:{message_id}"
        return bool(await get_client().exists(key))

    async def send(self, method: str, path: str, **values) -> httpx.Response:
        """The provider's answer to one request, such as the bytes of a file. A refusal raises
        ``error``."""
        async with self.stream(method, path, **values) as response:
            await response.aread()
            return response

    @asynccontextmanager
    async def stream(self, method: str, path: str, **values) -> AsyncIterator[httpx.Response]:
        """Keep a successful response open for the caller. Read a refusal before raising it."""
        async with (
            httpx.AsyncClient(headers=self.headers, timeout=self.timeout) as http,
            http.stream(method, f"{self.url}{path}", **values) as response,
        ):
            if response.is_success:
                yield response
                return
            await response.aread()
        try:
            reason = self.get_error_message(response)
        except (ValueError, KeyError):
            # A proxy in front of a provider answers some failures with no JSON, and a
            # provider can leave a field out of its error.
            reason = response.reason_phrase
        self.refused_status = response.status_code
        raise self.get_error(
            response,
            f"{self.name} answered {method} {self.url}{path} with HTTP {response.status_code}: "
            f"{reason}",
        )

    async def request(self, method: str, path: str, **values):
        """The JSON of the provider's answer to one request."""
        response = await self.send(method, path, **values)
        # A provider answers some calls, such as a delete, with no body.
        return response.json() if response.content else {}

    def get_error_message(self, response: httpx.Response) -> str:
        """What the error body of ``response`` says. A client reads the fields of its
        provider's error here. Without them, the message quotes the body as it is."""
        return response.text or response.reason_phrase

    def get_error(self, response: httpx.Response, message: str) -> DruksError:
        """The error of the refusal ``response``. A client whose error keeps more than its
        message makes the error here."""
        return self.error(message)

    @contextmanager
    def connecting(self, *, unreachable: str | None = None) -> Iterator[None]:
        """Around the calls that check what an operator pasted on the card. A refusal of the
        provider, and a provider that gives no answer, raise ServiceConnectError. A status of
        ``stopped_statuses`` raises ServiceStoppedError: the provider says that the credential
        cannot act."""
        try:
            yield
        except self.error as error:
            if self.refused_status in self.stopped_statuses:
                raise ServiceStoppedError(str(error)) from error
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the credential.
            logger.warning("Druks could not reach %s: %s", self.name, type(error).__name__)
            raise ServiceConnectError(
                unreachable or f"Druks could not reach {self.name}. Try again."
            ) from error
