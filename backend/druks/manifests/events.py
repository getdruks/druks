from sqlalchemy.ext.asyncio import AsyncSession

from druks.catalog import Catalog

from . import spec
from .folder import ManifestFile
from .schemas import WorkflowEventChoice


async def list_events(
    session: AsyncSession, files: list[ManifestFile]
) -> dict[str, WorkflowEventChoice]:
    """Each event that can start a workflow, by its name: of a webhook, or of a watcher of
    ``files``."""
    catalog = await Catalog.current(session)
    services = catalog.services
    # The files say what each watcher gives after the next start.
    webhooks = [event for event in catalog.events.values() if event.source == "webhook"]
    events = {}
    for event in sorted(webhooks, key=lambda event: (event.service or "", event.order)):
        service = services.get(event.service)
        events[event.name] = {
            "service": service.title if service else spec.make_label(event.name.partition(".")[0]),
            "label": event.label,
            "inputs": event.inputs,
            "sign_in": None,
            "schedule": None,
            "watcher": None,
        }
    for file in files:
        manifest = file.manifest
        if manifest and manifest.kind == "Watcher":
            service = services.get(manifest.watches)
            sign_in = None
            if service and await service.has_sign_in(session):
                sign_in = {"slug": service.slug, "access": list(service.auth.client.access)}
            events[manifest.emits.name] = {
                "service": service.title if service else spec.make_label(manifest.watches),
                "label": manifest.emits.label,
                "inputs": [
                    {"name": field.name, "type": field.type, "many": field.many, "optional": True}
                    for field in manifest.emits.fields
                ],
                "sign_in": sign_in,
                "schedule": manifest.runs.on_schedule,
                "watcher": {"name": manifest.name, "file": file.file_name},
            }
    return {name: WorkflowEventChoice.model_validate(event) for name, event in events.items()}
