import asyncio
import time
from collections.abc import Sequence

from drukbox_sdk import SandboxTemplate

from druks.durable.activity import set_run_phase
from druks.exceptions import ObjectNotFound
from druks.registry import iter_apps

from .client import sandbox_client
from .datastructures import Sandbox
from .exceptions import TemplateNotFound, TemplateUnavailable

_TEMPLATE_POLL_SECONDS = 5


def get_declared_sandboxes(*, extra: tuple[Sandbox, ...] = ()) -> dict[str, Sandbox]:
    declared = {sandbox.setup_script_hash: sandbox for sandbox in extra}
    for app in iter_apps():
        for workflow in app.workflows.all():
            declared[workflow.sandbox.setup_script_hash] = workflow.sandbox
    return declared


async def prepare_sandbox_templates(
    *, extra: tuple[Sandbox, ...] = (), labels: Sequence[str] = ()
) -> None:
    """Build the declared templates that ``labels`` names, or all of them, at the same
    time, each on the provider of its machine."""
    declared = {
        f"{sandbox.module}:{sandbox.setup}": sandbox
        for sandbox in get_declared_sandboxes(extra=extra).values()
    }
    if unknown := set(labels) - declared.keys():
        raise ObjectNotFound("sandbox", {"label": ", ".join(sorted(unknown))})
    await asyncio.gather(
        *(prepare_template(declared[label], label=label) for label in labels or declared)
    )


async def prepare_template(sandbox: Sandbox, *, label: str) -> None:
    template = await sandbox_client.create_template(
        setup_script=sandbox.read_setup_script().decode("utf-8"),
        provider=sandbox.get_machine().provider,
        base_image=sandbox.get_base_image() or None,
        label=label,
    )
    name = f"{label} on {template.provider}"
    if template.status == "available":
        print(f"{name}: already built")
        return
    print(f"{name}: building on {template.base_image}")
    started = time.monotonic()
    template = await wait_for_build(template, name=name)
    if template.status != "available":
        raise build_failed(name, template)
    print(f"{name}: available after {time.monotonic() - started:.0f}s")


async def wait_for_build(template: SandboxTemplate, *, name: str | None = None) -> SandboxTemplate:
    """Follow the build until it ends. With a ``name``, print each new step of the build
    under that name, for ``druks sandboxes build``. A run passes none and prints nothing."""
    started = time.monotonic()
    step = ""
    # The id follows the build. A lookup by script can answer with the template of another
    # provider.
    while template.status == "building":
        if name and template.build_step != step:
            step = template.build_step
            print(f"{name}: {step} ({time.monotonic() - started:.0f}s)")
        await asyncio.sleep(_TEMPLATE_POLL_SECONDS)
        template = await sandbox_client.reload_template(template.id)
    return template


def build_failed(name: str, template: SandboxTemplate) -> TemplateUnavailable:
    # A build that fails before its first step has none.
    step = f' in "{template.build_step}"' if template.build_step else ""
    return TemplateUnavailable(
        f"sandbox template {name} failed to build{step}: {template.last_error}"
    )


async def build_template(sandbox: Sandbox, *, label: str) -> SandboxTemplate:
    """The available template of the sandbox's script on the provider of its machine.
    Drukbox starts a build when it has none or a failed one, and the call waits for the
    build. A build that fails raises ``TemplateUnavailable``."""
    template = await sandbox_client.create_template(
        setup_script=sandbox.read_setup_script().decode("utf-8"),
        provider=sandbox.get_machine().provider,
        base_image=sandbox.get_base_image() or None,
        label=label,
    )
    if template.status == "building":
        await set_run_phase("sandbox_building")
        template = await wait_for_build(template)
    if template.status == "available":
        return template
    raise build_failed(label, template)


async def get_template_id(sandbox: Sandbox, *, wait: bool = True) -> str:
    """The id of the sandbox's available template on the provider of its machine."""
    setup_script_hash = sandbox.setup_script_hash
    try:
        template = await sandbox_client.get_template(
            provider=sandbox.get_machine().provider,
            base_image=sandbox.get_base_image(),
            setup_script_hash=setup_script_hash,
        )
    except TemplateNotFound as error:
        raise TemplateUnavailable(
            f"sandbox template {setup_script_hash} is missing. Run `druks sandboxes build`."
        ) from error

    if template.status == "building" and wait:
        await set_run_phase("sandbox_building")
        template = await wait_for_build(template)

    if template.status == "available":
        return template.id

    raise TemplateUnavailable(
        f"sandbox template {setup_script_hash} has status {template.status!r}. "
        "Run `druks sandboxes build`, and fix the setup if the build fails."
    )
