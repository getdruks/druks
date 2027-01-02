import hashlib
import json
import logging
from typing import ClassVar

from fastapi import HTTPException, Request, status
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import compile_path

from druks import signals
from druks.accounts.context import Delivery, current_delivery
from druks.accounts.exceptions import InvalidAssertionError
from druks.accounts.jwt import verify_claims
from druks.durable.deliveries import name_request, send_failed_again
from druks.durable.engine import bound_session
from druks.exceptions import PermissionDenied
from druks.registry import event_registry, service_registry, webhook_registry
from druks.settings import Settings

from .constants import PROBE_HEADER
from .deliveries import mark_delivery, mark_refusal, release_delivery
from .exceptions import EventNameTakenError

logger = logging.getLogger(__name__)


class WebhookEvent(BaseModel):
    """An event that a webhook publishes: its ``name`` and its typed fields. A subclass
    that sets ``name`` is the one class of that event in the installation, and each
    webhook that publishes the event fills it. ``druks check manifest`` reads its fields
    to check each ``onEvent``."""

    name: ClassVar[str]
    # What happens, as a person reads it: "A pull request opens in GitHub". An event can have
    # a field with the name ``label``.
    event_label: ClassVar[str] = ""

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        # A class with no name of its own holds the fields of several events.
        if "name" not in cls.__dict__:
            return
        if taken := event_registry.get(cls.name):
            raise EventNameTakenError(
                f"{cls.__module__}.{cls.__qualname__} is the event '{cls.name}', and "
                f"{taken.__module__}.{taken.__qualname__} is that event too. Give one event "
                "one class."
            )
        event_registry[cls.name] = cls

    async def publish(self) -> None:
        """Send the fields of the event to each subscriber of ``name``, as
        ``druks.signals.publish`` does, in the session that the code holds."""
        async with bound_session() as session:
            await signals.publish(session, self.name, **self.model_dump())


class Webhook:
    """The base class of one webhook of a provider: one category of its events.

    A subclass sets ``provider`` and ``category``, or overrides ``path``. It then
    implements ``request_is_authentic``, ``get_action``, and one ``on_<action>`` method
    for each action that it handles. The base class reads the body, checks the
    authentication, ignores a duplicate delivery, and calls the right ``on_<action>``
    method.

    A handler publishes an event as an instance of its ``WebhookEvent`` class.

    Set ``abstract = True`` on a class that Druks must not register. An example is an
    intermediate base that other subclasses inherit from.
    """

    abstract: bool = False
    provider: str | None = None
    category: str | None = None
    path: str | None = None
    # __init_subclass__ sets it on a concrete subclass.
    pattern = None

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)

        # A class that does not set ``abstract`` itself is not abstract. A parent thus
        # does not pass its abstractness to its subclasses. Only ``cls.__dict__``, not
        # the MRO, tells a declared value from an inherited one. Without this check, a
        # grandchild of an abstract base inherits ``abstract = True`` and never registers.
        if "abstract" not in cls.__dict__:
            cls.abstract = False

        if cls.abstract:
            return

        if not cls.path:
            if not cls.provider or not cls.category:
                raise TypeError(
                    f"Webhook {cls.__name__} has no path. Set `path`, or set both "
                    "`provider` and `category`."
                )
            cls.path = f"{cls.provider}/{cls.category}/"

        # Starlette's compile_path anchors to ``^/...$``. Druks stores the convention path
        # with no leading slash, such as ``"github/events/"``. The path then joins the
        # catch-all ``{hook_path:path}`` route of FastAPI. Druks compiles it with a leading
        # slash, so that the regex matches the shape that the router gives.
        cls.pattern, _, _ = compile_path("/" + cls.path)
        webhook_registry.register(cls)

    def __init__(self, request: Request, kwargs: dict, settings: Settings) -> None:
        self.request = request
        self.kwargs = kwargs
        self.settings = settings
        self.raw_body: bytes = b""
        self._data_cached = _UNSET

    @property
    def data(self):
        if self._data_cached is _UNSET:
            self._data_cached = self.get_data()
        return self._data_cached

    def get_data(self):
        """Parse the request body. The default decodes the raw bytes as JSON. Override it
        for a form-encoded payload or a signed envelope."""
        return json.loads(self.raw_body)

    def get_action(self) -> str:
        """Return the token that selects the ``on_<action>`` method that runs. The base
        class calls ``getattr(self, f"on_{action}")``. Return a string that is a valid
        Python identifier. Define the method that matches it."""
        raise NotImplementedError

    async def request_is_authentic(self) -> bool:
        """Return whether the request comes from the provider that it names. ``False``
        refuses the request with a generic 401. A subclass can also raise
        ``HTTPException`` itself for a more specific answer, for example 403
        "Repository not allowed"."""
        raise NotImplementedError

    def get_delivery_key(self) -> str | None:
        """A stable key that delivers each event at most once, or ``None``, which disables
        the check. The default is ``None``. A subclass returns a key such as the
        ``x-github-delivery`` header or a hash of the payload. The base class stores the
        key with ``deliveries.mark_delivery``. A second delivery of the key runs each signal
        again whose subscribers failed for good."""
        return

    def get_actor_id(self) -> str | None:
        """The provider's id for the person whose request this delivery is, or None when
        the delivery is no person's request.

        A run that the delivery starts runs as that person's account. Druks finds the
        account under the authority that the provider's ``Authentication.get_authority()``
        names.
        """
        return

    async def on_duplicate(self) -> Response:
        """The answer to a delivery of a key that Druks already stored. The default is a
        200 with a small JSON body. The provider then gets a success response and does not retry.
        The operator can find the replays in the logs."""
        return Response(
            content=b'{"accepted":false,"duplicate":true}',
            media_type="application/json",
        )

    async def on_unhandled(self, action: str) -> Response:
        """The answer when no ``on_<action>`` method matches. The default is a 200, so
        that an unknown event type of the provider does not start its retry loop.
        Override it to log or to raise."""
        return Response(
            content=b'{"accepted":true,"handled":false}',
            media_type="application/json",
        )

    async def respond_to_check(self) -> Response:
        """The answer to a GET of the address of the webhook. A provider such as Meta sends one
        to check the address before it sends events. The default refuses it, because most
        providers only send POST requests."""
        raise HTTPException(
            status.HTTP_405_METHOD_NOT_ALLOWED, "This webhook takes only POST requests."
        )

    def log_ignored(self, *, event: str, reason: str, **extra) -> None:
        # Operators search for ``webhook_ignored_reason=`` to find the events that
        # arrived and fired no handler. Keep the shape of the message stable.
        fields = {"webhook_event": event, "webhook_ignored_reason": reason, **extra}
        logger.info("webhook ignored: %s (%s)", reason, event, extra=fields)

    async def request_is_manager_signed(self) -> bool:
        """Whether the manager signed this forwarded event for this Druks: a JWT in
        ``X-Druks-Signature`` over the delivery and the body's SHA-256."""
        manager = self.settings.manager
        try:
            claims = await verify_claims(
                self.request.headers.get("x-druks-signature", ""),
                jwks_url=manager.jwks_url,
                issuer=manager.issuer,
                audience=manager.audience,
            )
        except InvalidAssertionError:
            return False
        delivery = f"{self.provider}:{self.get_delivery_key()}"
        digest = hashlib.sha256(self.raw_body).hexdigest()
        return claims.get("sub") == delivery and claims.get("body_sha256") == digest

    async def respond(self, session: AsyncSession) -> Response:
        self.raw_body = await self.request.body()

        # The manager forwards a managed service's events with its own signature.
        service = service_registry.get(self.provider)
        try:
            if service and service.is_managed():
                authentic = await self.request_is_manager_signed()
            else:
                authentic = await self.request_is_authentic()
            if not authentic:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="The webhook signature is not correct. Make sure that Druks trusts the "
                    "key or the secret that the sender signs with.",
                )
        except HTTPException as error:
            if (
                error.status_code == status.HTTP_401_UNAUTHORIZED
                and PROBE_HEADER not in self.request.headers
                and service
                and await service.is_set_up()
            ):
                await mark_refusal(service.slug)
            raise

        provider = self.provider or self.path
        key = self.get_delivery_key()
        is_new = await mark_delivery(provider, key)
        # The handler of a delivery with a failed signal committed, so only its failed signals
        # run again.
        if key and await send_failed_again(session, f"{provider}:{key}"):
            return Response(
                content=b'{"accepted":true,"sent_again":true}', media_type="application/json"
            )
        if not is_new:
            return await self.on_duplicate()

        # Redis can lose a claim, and a commit that fails here can land all the same. The
        # second delivery then names its signals as the first one did, and sends none twice.
        if key:
            name_request(session, f"{provider}:{key}")
        # The claim stays for the whole attempt, so that a concurrent duplicate still stops early.
        # If the handler or its commit fails, Druks releases the claim. The retry of the
        # provider then runs the handler again. Without the release, the retry counts as a
        # duplicate until the TTL of the claim ends. What the handler publishes commits here
        # and runs in the worker, so no failure of a subscriber comes back to the provider.
        try:
            action = self.get_action()
            handler = getattr(self, f"on_{action}", None)
            token = current_delivery.set(Delivery(provider, key, self.get_actor_id()))
            try:
                if handler:
                    response = await handler()
                else:
                    response = await self.on_unhandled(action)
            finally:
                current_delivery.reset(token)
            await session.commit()
            return response
        except PermissionDenied as error:
            # The handler itself started a run, and Druks refused the account of the
            # delivery. A second delivery gets the same answer. The claim thus stays. The
            # sender gets an acknowledgement.
            await session.rollback()
            logger.info("webhook refused: %s", error)
            return Response(
                content=b'{"accepted":false,"refused":true}', media_type="application/json"
            )
        except BaseException:
            await release_delivery(provider, key)
            raise


class _Unset:
    def __repr__(self) -> str:
        return "<UNSET>"


_UNSET = _Unset()
