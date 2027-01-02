"""The Service files, and the clients of the services that Python declares."""

import inspect
from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import cached_property
from types import NoneType
from typing import ClassVar

from druks.manifests import spec
from druks.manifests.exceptions import ManifestError, Refusal

from .base import Check, FileCheck


class ServiceCheck(FileCheck):
    def check_contents(self) -> Iterator[Refusal]:
        name = self.manifest.name
        if name in self.installation.python_services:
            yield self.refuse(
                "name",
                f"Druks has a service with the slug '{name}'. A Service file "
                "cannot take it. Give the file another name.",
            )


class ClientCheck(Check, ABC):
    """The check of ``caller``, a step or a watcher, against the client of the service
    ``slug``. The class of the client is the return annotation of ``get_client``, so the check
    makes no client."""

    caller_kind: ClassVar[str]
    # Whether the first argument of each call of such a caller is ``position``. Druks gives
    # it, and the file does not.
    takes_position: ClassVar[bool]
    # The key of the caller that names the service.
    service_key: ClassVar[str]
    # What Druks does with the client of a sign-in, and with the client of a card.
    sign_in_use: ClassVar[str]
    card_use: ClassVar[str]
    # What the author can do about a service whose client Druks cannot make.
    advice: ClassVar[str]

    def __init__(self, parent: Check, caller: spec.WorkflowStep | spec.Watcher, slug: str) -> None:
        super().__init__(parent)
        self.caller = caller
        self.slug = slug
        self.get_client = self.installation.client_factories.get(slug)

    def list_refusals(self) -> Iterator[Refusal]:
        if not self.get_client:
            yield self.refuse_no_client()
            return
        refusals = list(self.check_factory())
        yield from refusals or self.check_use()

    @abstractmethod
    def refuse_no_client(self) -> Refusal:
        """The refusal of a service with no client."""

    @abstractmethod
    def check_use(self) -> Iterator[Refusal]:
        """What the caller does with a client that Druks can make."""

    def check_factory(self) -> Iterator[Refusal]:
        """Druks makes the client of a sign-in with ``get_client(connection)``, and the client
        of a card with ``get_client()``. A service whose card takes a key or a sign-in client
        makes both, with ``get_client(connection=None)``."""
        slug = self.slug
        # Druks gives get_client the sign-in as its first argument, not by its name.
        parameters = inspect.signature(self.get_client).parameters
        taken = []

        for parameter in parameters.values():
            if parameter.kind == parameter.KEYWORD_ONLY:
                taken.append(f"{parameter.name} only as a keyword argument")
            else:
                taken.append(parameter.name)

        if slug in self.installation.key_or_sign_in_services:
            # ast-grep-ignore: rule-2 -- False and an empty string are different defaults.
            if taken != ["connection"] or parameters["connection"].default is not None:
                yield self.refuse(
                    self.service_key,
                    f"Druks can use the card of '{slug}' or a sign-in. "
                    f"Define get_client(connection=None) on '{slug}'.",
                )
        elif slug in self.installation.sign_in_services and taken != ["connection"]:
            yield self.refuse(
                self.service_key,
                f"People sign in to '{slug}', so Druks {self.sign_in_use} with the client that "
                f"get_client(connection) makes. The get_client of '{slug}' takes "
                f"{', '.join(taken) or 'nothing'}. {self.advice}",
            )
        elif slug not in self.installation.sign_in_services and taken:
            yield self.refuse(
                self.service_key,
                f"People do not sign in to '{slug}', so Druks {self.card_use} with the client "
                f"that get_client() makes. The get_client of '{slug}' takes "
                f"{', '.join(taken)}. {self.advice}",
            )

    def check_call(self) -> Iterator[Refusal]:
        try:
            self.read_signature()
        except ManifestError as error:
            yield from error.refusals

    def read_signature(self) -> inspect.Signature:
        """The signature of the ``call`` of the caller. Raise ``ManifestError`` when the client
        names no such call in ``calls``, or when ``with`` does not fit it."""
        call = self.caller.call
        slug, _, name = call.partition(".")
        try:
            client = inspect.signature(self.get_client, eval_str=True).return_annotation
        except NameError as error:
            reason = (
                f"Druks cannot read the annotations of the get_client of '{slug}': {error}. "
                "Import each name that they use at run time, not only for type checking."
            )
            raise ManifestError(refusals=[self.refuse("call", reason)]) from error
        calls = []
        # A client names its calls in a tuple, as ServiceClient does. The client of a library
        # names none, and its ``calls`` can be a part of its own API, as on AsyncCloudflare.
        names = getattr(client, "calls", ())
        for each in sorted(names) if type(names) is tuple else ():
            # The client comes first, and then the position of a watcher call.
            first = list(inspect.signature(getattr(client, each)).parameters)[1:2]
            if (first == ["position"]) == self.takes_position:
                calls.append(each)
        if name not in calls:
            kind = self.caller_kind
            reason = (
                f"The client of '{slug}' has no {kind} call '{name}'. A client names each call "
                f"that a file can make. Its {kind} calls are: {', '.join(calls) or 'none'}."
            )
            raise ManifestError(refusals=[self.refuse("call", reason)])
        # The client, and the position of a watcher, come before the arguments of ``with``.
        # Only a step reads the annotations, for its answer and its file arguments.
        given = [None, None] if self.takes_position else [None]
        try:
            signature = inspect.signature(getattr(client, name), eval_str=not self.takes_position)
            signature.bind(*given, **self.caller.arguments)
        except NameError as error:
            reason = (
                f"Druks cannot read the annotations of {call}: {error}. "
                "Import each name that they use at run time, not only for type checking."
            )
            raise ManifestError(refusals=[self.refuse("call", reason)]) from error
        except TypeError as error:
            reason = (
                f"'with' does not fit {call}: {error}. Give each argument that the call "
                "requires, and no argument that it does not take."
            )
            raise ManifestError(refusals=[self.refuse("with", reason)]) from error
        return signature


class StepClientCheck(ClientCheck):
    """The check of a step with ``call``. ``sign_ins`` holds the service of each sign-in that
    the step can act with, by name."""

    caller_kind = "step"
    takes_position = False
    service_key = "call"
    sign_in_use = "makes the call"
    card_use = "makes the call"
    advice = "Call another service."

    def __init__(self, parent: Check, step: spec.WorkflowStep, sign_ins: dict[str, str]) -> None:
        super().__init__(parent, step, step.call.partition(".")[0])
        self.sign_ins = sign_ins

    @cached_property
    def signature(self) -> inspect.Signature | None:
        """The signature of the call. None when the check refuses the client or the call."""
        if not self.get_client or any(self.check_factory()):
            return None
        try:
            return self.read_signature()
        except ManifestError:
            return None

    def refuse_no_client(self) -> Refusal:
        return self.refuse(
            "call",
            f"'{self.slug}' names no service with a client. Name a service of Druks whose "
            "client a step can call.",
        )

    def check_use(self) -> Iterator[Refusal]:
        yield from self.check_call()
        yield from self.check_answer()
        yield from self.check_access()

    def check_answer(self) -> Iterator[Refusal]:
        """A step gives no ``outputs`` to a call that the client annotates with no answer."""
        if (
            self.signature
            and self.caller.outputs
            and self.signature.return_annotation in (None, NoneType)
        ):
            yield self.refuse("outputs", f"{self.caller.call} gives no answer. Remove 'outputs'.")

    def check_access(self) -> Iterator[Refusal]:
        """A call of a service that people sign in to acts with one of ``sign_ins``, and
        ``access`` names what it needs of that sign-in alone. A call of another service acts
        with the client of its card, and takes no ``access``. A service whose card takes a key
        or a sign-in client is the first kind for a step with ``access`` or with one of
        ``sign_ins``, and else the second."""
        slug, access = self.slug, self.caller.access
        has_sign_in = slug in self.sign_ins.values()

        if slug in self.installation.key_or_sign_in_services and not access and not has_sign_in:
            return
        if slug in self.installation.sign_in_services:
            if not access:
                names = sorted(f"{slug}.{name}" for name in self.installation.access_names[slug])
                yield self.refuse(
                    "access",
                    f"People sign in to '{slug}', and the step has no 'access'. The call acts "
                    "with a sign-in, and 'access' names what the call needs of it. Add "
                    f"'access' with one of: {', '.join(names or [slug])}.",
                )
            for entry in access:
                named, _, name = entry.partition(".")
                if named != slug:
                    yield self.refuse(
                        "access",
                        f"'{entry}' names the service '{named}', and the step calls '{slug}'. "
                        f"The call gets only the sign-in to '{slug}'. Name '{slug}', or "
                        "remove the entry.",
                    )
                else:
                    yield from self.check_access_name(slug, name)
            if not has_sign_in:
                yield self.refuse(
                    "call",
                    f"People sign in to '{slug}', and nothing gives the step a sign-in. The "
                    "step gets one from its 'actor', from the key of the record, or from the "
                    "input of a workflow on a sign-in. Add 'actor'.",
                )
        elif access:
            yield self.refuse(
                "access",
                f"People do not sign in to '{slug}', so Druks makes the call with the client "
                "of its card. Remove 'access'.",
            )
