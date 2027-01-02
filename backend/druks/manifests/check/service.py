import inspect
from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import cached_property
from types import NoneType
from typing import ClassVar

from druks.manifests import spec
from druks.manifests.exceptions import ManifestError, Refusal

from .base import Check, FileCheck


class ServiceCheck(FileCheck, key="Service"):
    def check_contents(self) -> Iterator[Refusal]:
        name = self.manifest.name
        if name in self.installation.python_services:
            yield self.refuse(
                "name",
                f"Druks has a service with the slug '{name}'. A Service file "
                "cannot take it. Give the file another name.",
            )


class ClientCheck(Check, ABC):
    """The class of a client is the return annotation of ``get_client``, so the check makes no
    client."""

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
    def refuse_no_client(self) -> Refusal: ...

    @abstractmethod
    def check_use(self) -> Iterator[Refusal]: ...

    def check_factory(self) -> Iterator[Refusal]:
        slug = self.slug
        # Druks gives the sign-in by position, so a keyword-only parameter cannot take it.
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
        """Raise ``ManifestError`` when the client has no such call, when ``with`` does not fit
        it, or when Druks cannot read its annotations."""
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
        calls = self.list_calls(client)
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

    def list_calls(self, client: type) -> list[str]:
        """The names of the calls of ``client`` that a caller of this kind can make."""
        # A client names its calls in a tuple, as ServiceClient does, or in a list or a set. The
        # client of a library names none, and its ``calls`` can be a part of its own API, as
        # on AsyncCloudflare.
        names = getattr(client, "calls", ())
        if type(names) not in (tuple, list, set, frozenset):
            return []
        calls = []
        for name in sorted(names):
            # The client comes first, and then the position of a watcher call.
            parameters = list(inspect.signature(getattr(client, name)).parameters)
            has_position = parameters[1:2] == ["position"]
            if has_position == self.takes_position:
                calls.append(name)
        return calls


class StepClientCheck(ClientCheck):
    """``sign_ins`` holds, by name, the service of each sign-in that the step can act with."""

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
        """None when the check refuses the client or the call."""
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
        if (
            self.signature
            and self.caller.outputs
            and self.signature.return_annotation in (None, NoneType)
        ):
            yield self.refuse("outputs", f"{self.caller.call} gives no answer. Remove 'outputs'.")

    def check_access(self) -> Iterator[Refusal]:
        slug, access = self.slug, self.caller.access
        has_sign_in = slug in self.sign_ins.values()

        # The card can take a key, and the step asks for no sign-in: it calls with the card.
        if slug in self.installation.key_or_sign_in_services and not access and not has_sign_in:
            return
        if slug not in self.installation.sign_in_services:
            if access:
                yield self.refuse(
                    "access",
                    f"People do not sign in to '{slug}', so Druks makes the call with the client "
                    "of its card. Remove 'access'.",
                )
            return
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
