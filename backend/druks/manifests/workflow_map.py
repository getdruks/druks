"""The parts of an installation and the parts that each one uses, for the Map page.
``<kind>:<name>`` is the key of a part, such as ``Step:send-email``."""

from collections import defaultdict
from collections.abc import Iterable, Sequence

from blinker import signal
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks import registry
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.durable import Run
from druks.durable.enums import ACTIVE_STATES
from druks.settings import get_settings

from . import spec
from .events import get_event_service, list_webhook_events
from .folder import ManifestFile
from .schemas import WorkflowMapPart


def list_value_links(entries: Sequence[spec.Entry]) -> set[str]:
    """The service that types each value, also inside its ``fields``."""
    links = {f"Service:{entry.type}" for entry in entries if entry.type}
    for entry in entries:
        links |= list_value_links(entry.fields)
    return links


def list_service_links(names: list[str]) -> set[str]:
    """The part of the service that each name starts with: ``gmail`` of ``gmail.read``."""
    return {f"Service:{name.partition('.')[0]}" for name in names}


async def list_files_by_service() -> dict[str, set[str]]:
    """For each service, the names of the App, Workflow and Watcher files that use it,
    directly or through a Step file or a Watcher file."""
    manifest_files = await ManifestFile.read_all()
    parts = list_file_parts(manifest_files, list_event_sources(manifest_files), {})
    files = defaultdict(set)
    for part in parts.values():
        if part["kind"] not in ("App", "Workflow", "Watcher") or not part["file"]:
            continue
        links = set(part["uses"])
        for link in part["uses"]:
            if link.startswith(("Step:", "Watcher:")):
                links.update(parts[link]["uses"])
        for link in links:
            if link.startswith("Service:"):
                files[link.partition(":")[2]].add(part["name"])
    return files


def list_subscriptions(package: str, events: Iterable[str]) -> set[str]:
    return {
        name
        for name in events
        for receiver in signal(name).receivers_for(name)
        if f"{receiver.__module__}.".startswith(f"{package}.")
    }


def list_event_targets(files: list[ManifestFile]) -> dict[str, list[dict]]:
    """The direct users of each event, down to the workflow or record in an App file."""
    targets = defaultdict(list)
    manifests = [file.manifest for file in files if file.manifest]
    for manifest in manifests:
        if manifest.kind == "Workflow":
            for name in manifest.runs.on_event:
                targets[name].append({"kind": "Workflow", "name": manifest.name, "label": None})
        elif manifest.kind == "App":
            app = {"kind": "App", "name": manifest.name}
            for workflow in manifest.workflows:
                for name in workflow.runs.on_event:
                    targets[name].append({**app, "label": workflow.get_label()})
            for record in manifest.records:
                if record.saves:
                    for name in record.saves.on_event:
                        targets[name].append({**app, "label": record.get_list_label()})

    events = [part.emits.name for part in manifests if part.kind == "Watcher"]
    for subscriber in registry.app_registry.all():
        if not subscriber.builtin:
            for name in list_subscriptions(subscriber.package, events):
                targets[name].append({"kind": "App", "name": subscriber.name, "label": None})
    return targets


def list_workflow_links(
    workflow: spec.Workflow | spec.AppWorkflow,
    kind: str,
    files: dict[str, str],
    events: dict[str, str],
) -> set[str]:
    """What ``workflow``, of the kind ``kind``, uses. ``files`` gives the part of each
    Step and Workflow file by its name, and ``events`` gives the part that each event
    comes from."""
    links = list_value_links(workflow.inputs)
    if source := workflow.agent_source:
        # An input or a field of one workflow gives the agent, so the part is its own.
        links.add(f"Agent:{kind}:{source}")
    elif workflow.agent:
        links.add(f"Agent:{workflow.agent}")
    links |= {f"Workflow:{name}" for name in workflow.runs.on_workflow_finished}
    links |= {events[name] for name in workflow.runs.on_event if name in events}
    for step in workflow.steps:
        links |= list_service_links([*step.access, *step.secrets])
        if step.call:
            links |= list_service_links([step.call])
        if step.uses in files:
            links.add(files[step.uses])
    return links


def list_event_sources(files: list[ManifestFile]) -> dict[str, str]:
    events = {
        name: f"Service:{service.slug}"
        for name, event in list_webhook_events().items()
        if (service := get_event_service(event))
    }
    for file in files:
        if file.manifest and file.kind == "Watcher":
            events[file.manifest.emits.name] = f"Watcher:{file.name}"
    return events


def list_file_parts(
    manifest_files: list[ManifestFile], events: dict[str, str], live: dict[str, int]
) -> dict[str, dict]:
    """The part of each of ``manifest_files`` that Druks can read. ``live`` gives the number
    of live runs of each kind of run."""
    readable = [file for file in manifest_files if file.manifest]
    files = {
        file.name: f"{file.kind}:{file.name}"
        for file in readable
        if file.kind in ("Step", "Workflow")
    }
    step_files = {file.name: file.manifest for file in readable if file.kind == "Step"}
    workflow_files = {file.name: file.manifest for file in readable if file.kind == "Workflow"}
    parts = {}
    for file in readable:
        manifest = file.manifest
        part = {
            "kind": manifest.kind,
            "name": manifest.name,
            "title": spec.make_label(manifest.name),
            "description": manifest.description,
            "file": file.file_name,
            "uses": set(),
        }
        parts[f"{manifest.kind}:{manifest.name}"] = part
        workflows = {}
        records = {}
        match manifest.kind:
            case "Step":
                part["uses"] |= list_value_links(manifest.inputs)
                part["uses"] |= list_service_links([*manifest.access, *manifest.secrets])
                part["inputs"] = manifest.inputs
                part["outputs"] = manifest.outputs
            case "Watcher":
                part["uses"] |= list_service_links([manifest.watches, *manifest.access])
                part["event"] = manifest.emits.name
                part["schedule"] = manifest.runs.on_schedule
                part["timezone"] = get_settings().timezone
                part["live"] = live.get(manifest.name, 0)
            case "Workflow":
                workflows = {manifest.name: manifest}
                part["inputs"] = manifest.inputs
                part["outputs"] = manifest.list_typed_outputs(step_files, workflow_files)
            case "App":
                workflows = {f"{manifest.name}.{one.name}": one for one in manifest.workflows}
                records = {record.name: record for record in manifest.records}
                part["title"] = spec.make_label(manifest.name, app=True)
                part["icon"] = manifest.icon
                part["records"] = {
                    record.name: [field.name for field in record.fields]
                    for record in manifest.records
                }
                for record in manifest.records:
                    part["uses"] |= list_value_links(record.fields)
                    if record.saves:
                        part["uses"] |= {
                            events[name] for name in record.saves.on_event if name in events
                        }
        if workflows:
            part["workflows"] = []
            for kind, workflow in workflows.items():
                if source := workflow.agent_source:
                    parts[f"Agent:{kind}:{source}"] = {
                        "kind": "Agent",
                        "name": source,
                        "chosen_by": workflow.get_label(),
                        "title": f"From the {workflow.agent_source_label}",
                        "description": None,
                        "uses": set(),
                    }
                record = records.get(workflow.record)
                field = record.fields_by_name.get(workflow.runs.on_schedule) if record else None
                changed = {key.partition(".")[0] for key in workflow.runs.on_record_change}
                part["workflows"].append(
                    {
                        "name": workflow.name,
                        "label": workflow.get_label(),
                        "timezone": get_settings().timezone,
                        "record": workflow.record,
                        "record_labels": {
                            name: record.get_singular()
                            for name, record in records.items()
                            if name == workflow.record or name in changed
                        },
                        "schedule_label": (
                            spec.in_sentence(field.get_label(workflow.record)) if field else ""
                        ),
                        "runs": workflow.runs.model_dump(by_alias=True, exclude_defaults=True),
                        "steps": {
                            step.name: files[step.uses]
                            for step in workflow.steps
                            if step.uses in files
                        },
                        "uses": list_workflow_links(workflow, kind, files, events),
                        "live": live.get(kind, 0),
                    }
                )
            part["uses"] |= set().union(*(one["uses"] for one in part["workflows"]))
            part["live"] = sum(one["live"] for one in part["workflows"])
    return parts


async def get_workflow_map(session: AsyncSession, account: Account) -> dict[str, WorkflowMapPart]:
    """Each part by its key. ``uses`` holds the keys of the parts that it uses. ``live``
    counts the live runs that ``account`` may see."""
    files = await ManifestFile.check_all()
    counts = await session.execute(
        select(Run.kind, func.count())
        .where(Run.state.in_(ACTIVE_STATES), Run.is_visible_to(account))
        .group_by(Run.kind)
    )
    live = dict(counts.all())
    events = list_event_sources(files)
    parts = list_file_parts(files, events, live)
    for file in files:
        if file.file_name and not file.manifest:
            # A file that gives no kind can be a Workflow file.
            kind = file.kind if file.kind in ("App", "Step", "Watcher", "Service") else "Workflow"
            name = file.name or file.path.stem
            parts[f"{kind}:{name}"] = {
                "kind": kind,
                "name": name,
                "title": file.title,
                "description": None,
                "file": file.file_name,
                "uses": set(),
            }

    services = {service.slug: service for service in registry.service_registry.declared()}
    used_by = {slug: service.list_used_by() for slug, service in services.items()}
    for app in registry.app_registry.all():
        if not (app.builtin or app.has_app_file):
            parts[f"App:{app.name}"] = {
                "kind": "App",
                "name": app.name,
                "title": app.title,
                "icon": app.icon,
                "description": app.description or None,
                "live": sum(live.get(workflow.kind, 0) for workflow in app.workflows.all()),
                "uses": {f"Service:{slug}" for slug, names in used_by.items() if app.name in names},
            }
        if f"App:{app.name}" in parts:
            parts[f"App:{app.name}"]["uses"] |= {
                events[name] for name in list_subscriptions(app.package, events)
            }

    used = set().union(*(part["uses"] for part in parts.values()))
    for key, part in list(parts.items()):
        if part.get("event"):
            part["is_idle"] = key not in used
            # A watcher of Druks that starts nothing is no part of this installation's work.
            if part["is_idle"] and not part["file"]:
                del parts[key]
                continue
            loaded = registry.get_workflow(part["name"])
            if loaded and loaded.every:
                part["schedule"] = await loaded.get_schedule(session)
                part["is_paused"] = not await loaded.has_enabled_schedule(session)
        for workflow in part.get("workflows", []):
            name = workflow["name"]
            kind = f"{part['name']}.{name}" if part["kind"] == "App" else name
            loaded = registry.get_workflow(kind)
            if loaded and loaded.every:
                workflow["schedule"] = await loaded.get_schedule(session)
                workflow["is_paused"] = not await loaded.has_enabled_schedule(session)
    for agent in await Agent.list_for_account(session, account):
        parts[f"Agent:{agent.slug}"] = {
            "kind": "Agent",
            "name": agent.slug,
            "title": spec.without_group(agent.name),
            "description": agent.description or None,
            "agent_id": agent.id,
            "uses": set(),
        }
    problems = {file.file_name: file.problems for file in files if file.file_name}
    used = set().union(*(part["uses"] for part in parts.values()))
    for slug, service in services.items():
        key = f"Service:{slug}"
        file = parts[key]["file"] if key in parts else None
        # A service that nothing uses is on Connections. The map shows it only when its
        # file is not valid.
        if key not in used and not problems.get(file):
            parts.pop(key, None)
            continue
        parts[key] = {
            "kind": "Service",
            "name": slug,
            "title": service.title,
            "description": service.description or None,
            "file": file,
            "has_sign_in": await service.has_sign_in(session),
            "is_connected": await service.is_connected(),
            "uses": set(),
        }
    for part in parts.values():
        part["reasons"] = problems.get(part.get("file"), [])
        part["problems"] = len(part["reasons"])
        part["uses"] = sorted(part["uses"] & parts.keys())
        for workflow in part.get("workflows", []):
            workflow["uses"] = sorted(workflow["uses"] & parts.keys())
    return {key: WorkflowMapPart.model_validate(part) for key, part in parts.items()}
