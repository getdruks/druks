import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from operator import itemgetter
from typing import ClassVar

import httpx

from druks.exceptions import DruksError
from druks.redis import get_client

from .constants import RESULTS_PER_POLL, SENT_MESSAGE_PREFIX, SENT_MESSAGE_TTL_SECONDS
from .exceptions import ServiceConnectError, ServiceStoppedError

logger = logging.getLogger(__name__)


class ServiceClient:
    """The requests of the client of one service. A client names its provider in ``name`` and
    the error of a refusal in ``error``. It sets ``url`` when it is made, and its credential
    in ``auth`` or ``headers``. It reads the provider's error body in ``get_error_message``.

    ``calls`` names each method that a file can name in ``call``. A Watcher file calls a
    method whose first argument is ``position``, and a step calls each other one. A file
    calls no other method."""

    name: str
    error: type[DruksError]
    url: str
    headers: dict[str, str] | None = None
    auth: httpx.Auth | None = None
    refused_status: int | None = None
    # The statuses that the provider answers a credential that cannot act with.
    stopped_statuses: ClassVar[tuple[int, ...]] = (401,)
    timeout = httpx.Timeout(30.0, connect=5.0)
    calls: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def check_arguments(cls, call: str, arguments: dict) -> None:
        """Refuse the arguments of the method ``call`` that the client can refuse with no
        request, with the error of the client. A file is what a record holds of it, with its
        ``content_type``. Druks calls this before a person sends or approves the values, so
        the person learns of a refusal before the call runs."""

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
            httpx.AsyncClient(headers=self.headers, auth=self.auth, timeout=self.timeout) as http,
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


class SocialMediaClient(ServiceClient):
    """The client of a social media service, which publishes posts and reads their figures.
    A client lists its posts in ``list_published_posts`` and reads the figures of one in
    ``get_figures``."""

    async def list_due_results(
        self, position: dict | None, *, hours: Sequence[float] = (48, 168)
    ) -> tuple[dict, list[dict]]:
        """The results of the published posts that reached an age in ``hours`` after
        ``position``, and the position after them. An age counts from the time
        ``published_at`` of the post. A post that reached more than one age gives one result,
        for the newest age, because the provider has only the figures of now. A poll reads
        the figures of at most ``RESULTS_PER_POLL`` posts, the posts that became due first,
        and the rest come with the next position. Without a position, the position of now
        and no result, so a post gives no result for an age that it reached before.

        The position holds ``since``: each age that a post reached before it is done. It is
        the time of the poll when no post waits, and else the time when the first waiting
        post became due. It also holds ``done``, the newest age done of each post that the
        search of the poll found, so that no poll gives an age twice."""
        now = datetime.now(UTC)
        if not position:
            return {"since": now.isoformat(), "done": {}}, []
        ages = sorted(hours)
        since = datetime.fromisoformat(position["since"])
        posts = await self.list_published_posts(
            since - timedelta(hours=ages[-1]), now - timedelta(hours=ages[0])
        )
        due = []
        for post in posts:
            reached = [
                age
                for age in ages
                if age > position["done"].get(post["id"], 0)
                and since <= post["published_at"] + timedelta(hours=age) <= now
            ]
            if reached:
                due_at = post["published_at"] + timedelta(hours=reached[0])
                due.append({**post, "hours": reached[-1], "due_at": due_at})
        due.sort(key=itemgetter("due_at"))
        sent, waiting = due[:RESULTS_PER_POLL], due[RESULTS_PER_POLL:]
        results = []
        for post in sent:
            figures = await self.get_figures(post)
            results.append(
                {
                    "live_post": post["live_post"],
                    "hours": post["hours"],
                    "observed_at": datetime.now(UTC),
                    **figures,
                }
            )
        done = {**position["done"], **{post["id"]: post["hours"] for post in sent}}
        found = {post["id"] for post in posts}
        position = {
            "since": (waiting[0]["due_at"] if waiting else now).isoformat(),
            "done": {post_id: age for post_id, age in done.items() if post_id in found},
        }
        return position, results

    async def list_published_posts(self, since: datetime, until: datetime) -> list[dict]:
        """Each post that the provider published from ``since`` to ``until``, with its ``id``,
        the time ``published_at``, and ``live_post``, the key that each comment on it carries."""
        raise NotImplementedError

    async def get_figures(self, post: dict) -> dict:
        """The ``views``, ``likes``, ``comments`` and ``shares`` of ``post``. A figure that
        the provider does not give is ``None``."""
        raise NotImplementedError
