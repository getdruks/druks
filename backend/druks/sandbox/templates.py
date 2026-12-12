import asyncio
import time
from collections.abc import Sequence

from drukbox_sdk import SandboxTemplate

from druks.durable.activity import set_run_phase
from druks.exceptions import ObjectNotFound
from druks.registry import iter_apps
from druks.settings import get_settings

from .client import sandbox_client
from .datastructures import Sandbox
from .exceptions import TemplateNotFound, TemplateUnavailable

_TEMPLATE_POLL_SECONDS = 5


def get_declared_sandboxes(*, extra: tuple[Sandbox, ...] = ()) -> dict[str, Sandbox]:
    declared = {sandbox.setup_script_hash: sandbox for sandbox in extra}
    for app in iter_apps():
        for workflow in app.workflows.all():
            declared[workflow.sandbox.setup_script_hash] = workflow.sandbox
        for session in app.browser_sessions.all():
            declared[session.sandbox.setup_script_hash] = session.sandbox
    return declared


async def prepare_sandbox_templates(
    *,
    extra: tuple[Sandbox, ...] = (),
    labels: Sequence[str] = (),
    providers: Sequence[str] = (),
) -> None:
    """Build the declared templates that ``labels`` names, or all of them. Each builds on
    the named ``providers``, or on the provider of the default machine. A sandbox that
    names its provider builds only there. When ``providers`` leaves that provider out, the
    sandbox is skipped, and a sandbox that ``labels`` names raises. A box on another
    provider builds its template on first use."""
    declared = {
        f"{sandbox.module}:{sandbox.setup}": sandbox
        for sandbox in get_declared_sandboxes(extra=extra).values()
    }
    if unknown := set(labels) - declared.keys():
        raise ObjectNotFound("sandbox", {"label": ", ".join(sorted(unknown))})
    # With no machines, Druks names no provider, and Drukbox builds on its default one.
    targets = list(dict.fromkeys(providers)) or [get_settings().sandbox.default_machine.provider]
    for label in labels or declared:
        sandbox = declared[label]
        if sandbox.provider and providers and sandbox.provider not in providers:
            if label in labels:
                raise TemplateUnavailable(
                    f"sandbox template {label} runs only on {sandbox.provider}. "
                    f"Name it with --provider {sandbox.provider}."
                )
            print(f"{label}: runs only on {sandbox.provider}, skipped")
            continue
        for provider in [sandbox.provider] if sandbox.provider else targets:
            template = await sandbox_client.create_template(
                setup_script=sandbox.read_setup_script().decode("utf-8"),
                provider=provider,
                base_image=sandbox.get_base_image(provider) or None,
                label=label,
            )
            name = f"{label} on {template.provider}"
            if template.status == "available":
                print(f"{name}: already built")
                continue
            print(f"{name}: building on {template.base_image}")
            started = time.monotonic()
            template = await wait_for_build(sandbox, template, provider=provider)
            if template.status != "available":
                raise TemplateUnavailable(
                    f"sandbox template {name} failed to build: {template.last_error}"
                )
            print(f"{name}: available after {time.monotonic() - started:.0f}s")


async def wait_for_build(
    sandbox: Sandbox, template: SandboxTemplate, *, provider: str
) -> SandboxTemplate:
    base_image = sandbox.get_base_image(provider)
    while template.status == "building":
        await asyncio.sleep(_TEMPLATE_POLL_SECONDS)
        template = await sandbox_client.get_template(
            provider=provider,
            base_image=base_image,
            setup_script_hash=sandbox.setup_script_hash,
        )
    return template


async def build_template(
    sandbox: Sandbox, *, label: str, provider: str, until_built: bool = True
) -> SandboxTemplate:
    """The template of the sandbox's script on the provider. Drukbox starts a build when it
    has none or a failed one. With ``until_built``, the call waits for the build and raises
    ``TemplateUnavailable`` unless the template is available. Without it, the template
    comes back as the build starts."""
    template = await sandbox_client.create_template(
        setup_script=sandbox.read_setup_script().decode("utf-8"),
        provider=provider,
        base_image=sandbox.get_base_image(provider) or None,
        label=label,
    )
    if not until_built:
        return template
    if template.status == "building":
        await set_run_phase("sandbox_building")
        template = await wait_for_build(sandbox, template, provider=provider)
    if template.status == "available":
        return template
    raise TemplateUnavailable(f"sandbox template {label} failed to build: {template.last_error}")


async def get_template_id(sandbox: Sandbox, *, provider: str, wait: bool = True) -> str:
    """The id of the sandbox's available template on the provider of the box's machine.
    A box that waits gets a template that does not exist yet built on first use."""
    setup_script_hash = sandbox.setup_script_hash
    try:
        template = await sandbox_client.get_template(
            provider=provider,
            base_image=sandbox.get_base_image(provider),
            setup_script_hash=setup_script_hash,
        )
    except TemplateNotFound as error:
        if wait:
            label = f"{sandbox.module}:{sandbox.setup}"
            return (await build_template(sandbox, label=label, provider=provider)).id
        raise TemplateUnavailable(
            f"sandbox template {setup_script_hash} is missing. Run `druks sandboxes build`."
        ) from error

    if template.status == "building" and wait:
        await set_run_phase("sandbox_building")
        template = await wait_for_build(sandbox, template, provider=provider)

    if template.status == "available":
        return template.id

    raise TemplateUnavailable(
        f"sandbox template {setup_script_hash} has status {template.status!r}. "
        "Run `druks sandboxes build`, and fix the setup if the build fails."
    )
