"""The Map page: the parts of an installation and the parts that each one uses."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from functools import cached_property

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
from .files import FILE_CLASSES, WatcherFile
from .folder import ManifestFolder
from .schemas import WorkflowMapPart


class WorkflowMap:
    """The parts of the installation that ``folder`` belongs to, and the parts that each one
    uses. ``<kind>:<name>`` is the key of a part, such as ``Step:send-email``."""

    def __init__(self, folder: ManifestFolder) -> None:
        self.folder = folder
        self.manifests = folder.manifests

    @cached_property
    def file_keys(self) -> dict[str, str]:
        """The key of each Step and Workflow file, by the name that a ``uses`` step gives."""
        return {
            file.name: f"{file.type_name}:{file.name}"
            for file in self.folder.files
            if file.manifest and file.can_be_used
        }

    @cached_property
    def events(self) -> dict[str, str]:
        """The key of the part that each event comes from: a service or a watcher."""
        events = {
            name: f"Service:{service.slug}"
            for name, event in list_webhook_events().items()
            if (service := get_event_service(event))
        }
        for file in self.folder.list_files(WatcherFile):
            if file.manifest:
                events[file.manifest.emits.name] = f"Watcher:{file.name}"
        return events

    @classmethod
    def list_value_links(cls, entries: Sequence[spec.Entry]) -> set[str]:
        """The service that types each value, also inside its ``fields``."""
        links = {f"Service:{entry.type}" for entry in entries if entry.type}
        for entry in entries:
            links |= cls.list_value_links(entry.fields)
        return links

    @staticmethod
    def list_service_links(names: Iterable[str]) -> set[str]:
        """The part of the service that each name starts with: ``gmail`` of ``gmail.read``."""
        return {f"Service:{name.partition('.')[0]}" for name in names}

    @staticmethod
    def list_subscriptions(package: str, events: Iterable[str]) -> set[str]:
        """Each of ``events`` that the code of ``package`` subscribes to."""
        return {
            name
            for name in events
            for receiver in signal(name).receivers_for(name)
            if f"{receiver.__module__}.".startswith(f"{package}.")
        }

    def list_workflow_links(
        self, kind: str, workflow: spec.Workflow | spec.AppWorkflow
    ) -> set[str]:
        """The keys of what ``workflow``, whose runs are of ``kind``, uses."""
        links = self.list_value_links(workflow.inputs)
        if source := workflow.agent_source:
            # An input or a field of one workflow gives the agent, so the part is its own.
            links.add(f"Agent:{kind}:{source}")
        elif workflow.agent:
            links.add(f"Agent:{workflow.agent}")
        links |= {f"Workflow:{name}" for name in workflow.runs.on_workflow_finished}
        links |= {self.events[name] for name in workflow.runs.on_event if name in self.events}
        for step in workflow.steps:
            links |= self.list_service_links([*step.access, *step.secrets])
            if step.call:
                links |= self.list_service_links([step.call])
            if step.uses in self.file_keys:
                links.add(self.file_keys[step.uses])
        return links

    @staticmethod
    def get_record_labels(
        workflow: spec.Workflow | spec.AppWorkflow, records: dict[str, spec.Record]
    ) -> dict:
        """The label of each of ``records`` that ``workflow`` works on or waits for, and of the
        field that holds the time of its start."""
        names = {key.partition(".")[0] for key in workflow.runs.on_record_change}
        names.add(workflow.record)
        labels = {name: record.get_label() for name, record in records.items() if name in names}
        record = records.get(workflow.record)
        field = record.fields_by_name.get(workflow.runs.on_schedule) if record else None
        return {"record_labels": labels, "schedule_label": field.get_label() if field else ""}

    def list_event_targets(self) -> dict[str, list[dict]]:
        """The direct users of each event, down to the workflow or record in an App file."""
        targets = defaultdict(list)
        for manifest in self.manifests.values():
            user = {"kind": manifest.kind, "name": manifest.name}
            for workflow in manifest.list_workflows().values():
                # The one workflow of a Workflow file has the name of the file.
                label = None if workflow is manifest else workflow.get_label()
                for name in workflow.runs.on_event:
                    targets[name].append({**user, "label": label})
            for record in manifest.records_by_name.values():
                if record.saves:
                    for name in record.saves.on_event:
                        targets[name].append({**user, "label": record.get_label_plural()})

        events = self.manifests.watchers_by_event
        for subscriber in registry.app_registry.all():
            if not subscriber.builtin:
                for name in self.list_subscriptions(subscriber.package, events):
                    targets[name].append({"kind": "App", "name": subscriber.name, "label": None})
        return targets

    def list_file_parts(self, live: dict[str, int]) -> dict[str, dict]:
        """The part of each file that Druks can read, and the part of each agent that an input
        or a field of a workflow gives. ``live`` gives the number of live runs of each kind of
        run."""
        parts = {}
        for file in self.folder.files:
            manifest = file.manifest
            if not manifest:
                continue
            uses = self.list_value_links(file.typed_entries)
            uses |= self.list_service_links(file.service_names)
            for record in manifest.records_by_name.values():
                if record.saves:
                    events = [name for name in record.saves.on_event if name in self.events]
                    uses |= {self.events[name] for name in events}
            workflows = []
            agents = {}
            for kind, workflow in manifest.list_workflows().items():
                links = self.list_workflow_links(kind, workflow)
                uses |= links
                workflows.append(
                    {
                        "kind": kind,
                        "name": workflow.name,
                        "label": workflow.get_label(),
                        "timezone": get_settings().timezone,
                        "record": workflow.record,
                        **self.get_record_labels(workflow, manifest.records_by_name),
                        "runs": workflow.runs.model_dump(by_alias=True, exclude_defaults=True),
                        "steps": {
                            step.name: self.file_keys[step.uses]
                            for step in workflow.steps
                            if step.uses in self.file_keys
                        },
                        "uses": links,
                        "live": live.get(kind, 0),
                    }
                )
                if source := workflow.agent_source:
                    agents[f"Agent:{kind}:{source}"] = {
                        "kind": "Agent",
                        "name": source,
                        "chosen_by": workflow.get_label(),
                        "title": f"From the {workflow.agent_source_label}",
                        "description": None,
                        "uses": set(),
                    }
            parts[f"{manifest.kind}:{manifest.name}"] = {
                "kind": manifest.kind,
                "name": manifest.name,
                "title": spec.make_label(manifest.name),
                "description": manifest.description,
                "file": file.file_name,
                "uses": uses,
                "live": sum(live.get(kind, 0) for kind in file.run_kinds),
                "workflows": workflows,
                **file.get_map_fields(self.manifests),
            }
            parts |= agents
        return parts

    def list_files_by_service(self) -> dict[str, set[str]]:
        """For each service, the names of the App, Workflow and Watcher files that use it,
        directly or through a Step file or a Watcher file."""
        parts = self.list_file_parts(live={})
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

    def list_unreadable_parts(self) -> dict[str, dict]:
        """The part of each file of the folder that Druks cannot read."""
        parts = {}
        for file in self.folder.files:
            if file.file_name and not file.manifest:
                # A file of no known type can be a Workflow file.
                kind = file.type_name if file.type_name in FILE_CLASSES else "Workflow"
                name = file.name or file.path.stem
                parts[f"{kind}:{name}"] = {
                    "kind": kind,
                    "name": name,
                    "title": file.title,
                    "description": None,
                    "file": file.file_name,
                    "uses": set(),
                }
        return parts

    def list_package_parts(self, live: dict[str, int]) -> dict[str, dict]:
        """The part of each app that only a Python package declares."""
        used_by = {
            service.slug: service.list_used_by() for service in registry.service_registry.declared()
        }
        return {
            f"App:{app.name}": {
                "kind": "App",
                "name": app.name,
                "title": app.title,
                "icon": app.icon,
                "description": app.description or None,
                "live": sum(live.get(workflow.kind, 0) for workflow in app.workflows.all()),
                "uses": {f"Service:{slug}" for slug, names in used_by.items() if app.name in names},
            }
            for app in registry.app_registry.all()
            if not (app.builtin or app.has_app_file)
        }

    async def list_parts(
        self, session: AsyncSession, account: Account
    ) -> dict[str, WorkflowMapPart]:
        """Each part by its key. The folder is the one of ``ManifestFolder.check_all``.
        ``uses`` holds the keys of the parts that it uses. ``live`` counts the live runs that
        ``account`` may see."""
        counts = await session.execute(
            select(Run.kind, func.count())
            .where(Run.state.in_(ACTIVE_STATES), Run.is_visible_to(account))
            .group_by(Run.kind)
        )
        live = dict(counts.all())
        parts = self.list_file_parts(live)
        parts |= self.list_unreadable_parts()
        parts |= self.list_package_parts(live)
        for app in registry.app_registry.all():
            if f"App:{app.name}" in parts:
                parts[f"App:{app.name}"]["uses"] |= {
                    self.events[name] for name in self.list_subscriptions(app.package, self.events)
                }

        used = set().union(*(part["uses"] for part in parts.values()))
        for key, part in list(parts.items()):
            if part.get("event"):
                part["is_idle"] = key not in used
                # A watcher of Druks that starts nothing is no part of this installation's work.
                if part["is_idle"] and not part["file"]:
                    del parts[key]
                    continue
                part |= await self.read_schedule(session, part["name"])
            for workflow in part.get("workflows", []):
                workflow |= await self.read_schedule(session, workflow["kind"])
        for agent in await Agent.list_for_account(session, account):
            parts[f"Agent:{agent.slug}"] = {
                "kind": "Agent",
                "name": agent.slug,
                "title": agent.name,
                "description": agent.description or None,
                "agent_id": agent.id,
                "uses": set(),
            }

        problems = {file.file_name: file.problems for file in self.folder.files if file.file_name}
        used = set().union(*(part["uses"] for part in parts.values()))
        for service in registry.service_registry.declared():
            key = f"Service:{service.slug}"
            file = parts[key]["file"] if key in parts else None
            # A service that nothing uses is on Connections. The map shows it only when its
            # file is not valid.
            if key not in used and not problems.get(file):
                parts.pop(key, None)
                continue
            parts[key] = {
                "kind": "Service",
                "name": service.slug,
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

    @staticmethod
    async def read_schedule(session: AsyncSession, kind: str) -> dict:
        """The schedule of the workflow ``kind`` that this process runs, which an admin can
        change or pause. Empty when it has none."""
        workflow = registry.get_workflow(kind)
        if not workflow or not workflow.every:
            return {}
        return {
            "schedule": await workflow.get_schedule(session),
            "is_paused": not await workflow.has_enabled_schedule(session),
        }
