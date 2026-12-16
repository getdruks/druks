from druks import registry
from druks.services import Service
from druks.webhooks import WebhookEvent

from . import spec
from .schemas import WorkflowEventChoice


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


def list_events(manifests: dict[str, spec.Manifest]) -> dict[str, WorkflowEventChoice]:
    """Each event that can start a workflow, by its name."""
    events = {}
    for name, event in list_webhook_events().items():
        service = get_event_service(event)
        events[name] = {
            "service": service.title if service else spec.make_label(name.partition(".")[0]),
            "label": event.event_label or None,
            "fields": list(event.model_fields),
            "schedule": None,
        }
    titles = {service.slug: service.title for service in registry.service_registry.declared()}
    for manifest in manifests.values():
        if manifest.kind == "Watcher":
            events[manifest.emits.name] = {
                "service": titles.get(manifest.watches, spec.make_label(manifest.watches)),
                "label": manifest.emits.label,
                "fields": manifest.emits.fields,
                "schedule": manifest.runs.on_schedule,
            }
    return {name: WorkflowEventChoice.model_validate(event) for name, event in events.items()}
