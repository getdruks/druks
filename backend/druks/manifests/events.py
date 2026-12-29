from datetime import datetime
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.services import Service
from druks.webhooks import WebhookEvent

from . import spec
from .schemas import WorkflowEventChoice

# What an input declares for a field of each type. A description can be longer than a
# ``text`` holds, and then no run starts, so a text is ``markdown``. An ``ask`` takes no
# list of ``markdown``, so a list of texts stays ``text``.
INPUT_TYPES = {
    str: {"type": "markdown"},
    list[str]: {"type": "text", "many": True},
    int: {"type": "number"},
    float: {"type": "number"},
    bool: {"type": "boolean"},
    datetime: {"type": "time"},
}
INPUT_TYPES |= {python_type | None: declaration for python_type, declaration in INPUT_TYPES.items()}


def list_webhook_events() -> dict[str, type[WebhookEvent]]:
    return {
        name: event
        for name, event in registry.event_registry.items()
        # The event of a loaded Watcher file is in the registry too.
        if issubclass(event, WebhookEvent)
    }


def get_event_service(event: type[WebhookEvent]) -> type[Service] | None:
    """The service whose package defines ``event``. An event that several services
    publish, such as ``ticket.created``, has none."""
    for service in registry.service_registry.declared():
        package = service.__module__.rpartition(".")[0]
        if f"{event.__module__}.".startswith(f"{package}."):
            return service
    return


def list_event_values(event: type[WebhookEvent]) -> list[dict]:
    """The fields of ``event`` that an input of a Workflow file can take. Each one is
    optional, because a delivery can leave a field empty, and Druks gives no empty value
    to a start."""
    return [
        {"name": name, "optional": True} | INPUT_TYPES[field.annotation]
        for name, field in event.model_fields.items()
        if field.annotation in INPUT_TYPES
    ]


async def list_events(
    session: AsyncSession, manifests: dict[str, spec.Manifest]
) -> dict[str, WorkflowEventChoice]:
    """Each event that can start a workflow, by its name. ``manifests`` holds each watcher
    that comes with a service by its absolute path, as ``folder.read_folder`` gives it."""
    events = {}
    for name, event in list_webhook_events().items():
        service = get_event_service(event)
        events[name] = {
            "service": service.title if service else spec.make_label(name.partition(".")[0]),
            "label": event.event_label or None,
            "inputs": list_event_values(event),
            "sign_in": None,
            "schedule": None,
            "watcher": None,
        }
    services = {service.slug: service for service in registry.service_registry.declared()}
    for file_name, manifest in manifests.items():
        if manifest.kind == "Watcher":
            service = services.get(manifest.watches)
            sign_in = None
            if service and await service.has_sign_in(session):
                access = list(service.Authentication.get_client().access)
                sign_in = {"slug": service.slug, "access": access}
            events[manifest.emits.name] = {
                "service": service.title if service else spec.make_label(manifest.watches),
                "label": manifest.emits.label,
                "inputs": [
                    {"name": field.name, "type": field.type, "many": field.many, "optional": True}
                    for field in manifest.emits.fields
                ],
                "sign_in": sign_in,
                "schedule": manifest.runs.on_schedule,
                "watcher": {
                    "name": manifest.name,
                    "file": None if Path(file_name).is_absolute() else str(file_name),
                },
            }
    return {name: WorkflowEventChoice.model_validate(event) for name, event in events.items()}
