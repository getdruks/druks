"""What a box gets: secrets, sign-ins and a script."""

from collections.abc import Iterator

from druks.manifests import spec
from druks.manifests.exceptions import Refusal
from druks.services.github import Github

from .base import Check
from .script import BashCheck, PythonCheck


class BoxCheck(Check):
    """The check of ``step``, which runs in a box: a step with ``run`` or ``instruction``, or a
    Step file. ``sign_ins`` holds the service of each value that can give a sign-in to the box,
    by the name of the value: the key of the record, the input of a workflow on a sign-in, or an
    input of a Step file. With ``has_repository``, the repository of the workflow gives the box
    its GitHub token, so that GitHub needs no value of ``sign_ins``."""

    step: spec.WorkflowStep | spec.Step
    sign_ins: dict[str, str]
    has_repository: bool

    def check_secrets(self) -> Iterator[Refusal]:
        secret_fields = self.installation.secret_fields
        for secret in self.step.secrets:
            slug, _, field = secret.partition(".")
            if not field:
                yield self.refuse(
                    "secrets",
                    f"'{secret}' has no dot. A secret is a secret field of a service, such as "
                    "cloudflare.api_token. To give the box a sign-in, name its service in "
                    "'access', such as gmail.read.",
                )
            elif slug not in secret_fields:
                yield self.refuse(
                    "secrets",
                    f"'{secret}' names the service '{slug}', and no such service exists. Name "
                    "a service of Druks or a Service file.",
                )
            elif field not in secret_fields[slug]:
                yield self.refuse(
                    "secrets",
                    f"'{field}' is not a secret field of the service '{slug}'. Its secret "
                    f"fields are: {', '.join(sorted(secret_fields[slug])) or 'none'}.",
                )
            elif slug in self.installation.services_no_box_holds:
                yield self.refuse(
                    "secrets",
                    f"Druks gives no secret of the service '{slug}' to a box. A box holds a "
                    "secret only of a service that declares a host and has no key that issues "
                    "tokens. Name such a service.",
                )

    def check_access(self) -> Iterator[Refusal]:
        """Each entry of ``access`` is a service, or a service and one of its names with a dot
        between them, and something gives the box a sign-in to that service."""
        sign_in_services = self.installation.sign_in_services
        for entry in self.step.access:
            slug, _, name = entry.partition(".")
            if slug not in self.installation.secret_fields:
                yield self.refuse(
                    "access",
                    f"'{entry}' names the service '{slug}', and no such service exists. "
                    "Name a service that people sign in to.",
                )
            elif slug not in sign_in_services:
                yield self.refuse(
                    "access",
                    f"People do not sign in to '{slug}'. 'access' names a service that "
                    f"people sign in to. Name a secret field of '{slug}' in 'secrets'.",
                )
            elif slug not in self.sign_ins.values() and not (
                self.has_repository and slug == Github.slug
            ):
                repository = ""
                if slug == Github.slug:
                    repository = (
                        " For GitHub, a field or an input of the type 'repository' also "
                        "gives the box a token, for that repository."
                    )
                yield self.refuse(
                    "access",
                    f"Nothing gives the box a sign-in to '{slug}'. A box gets the sign-in "
                    "that the key of the record holds when the key is typed with the "
                    "service, the input typed with the service of a workflow that takes "
                    "the event of a watcher on a sign-in, or such an input of a Step file. "
                    "Each other workflow with no record gets no sign-in, because each "
                    f"person who can use it sees its runs.{repository} Add such a key or "
                    f"such an input, or remove '{entry}'.",
                )
            elif not sign_in_services[slug]:
                yield self.refuse(
                    "access",
                    f"The service '{slug}' declares no host. A box sends a sign-in only to "
                    "the host of its service. Name a service that declares a host.",
                )
            else:
                yield from self.check_access_name(slug, name)

    def check_script(self) -> Iterator[Refusal]:
        if self.step.run:
            # A script with no ``shell`` is bash.
            script_class = PythonCheck if self.step.shell == "python" else BashCheck
            yield from script_class(self, "run", self.step.run).list_refusals()
