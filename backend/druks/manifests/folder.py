"""The files of the manifests folder, as an admin reads and changes them on the Workflows
page. Druks loads a file only when it starts, so the folder can differ from what this
process runs."""

import asyncio
import os
import re
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import pydantic
import yaml

from druks import registry
from druks.apps_box.packages import list_folders, read_record
from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.settings import get_settings

from . import check, spec
from .exceptions import ManifestError

# A save and a remove each check the folder and then change it, so one runs at a time.
FOLDER_LOCK = "manifests"


def read_folder() -> tuple[dict[str, spec.Manifest], dict[str, list[str]]]:
    """Local manifests by file name and the watchers of services by absolute path. Then the
    problems of each invalid file, by file name. A file with the right shape is
    invalid too when a name in it is taken or points to nothing. A file that is no UTF-8
    text is in neither, because no editor holds it."""
    manifests = {}
    problems: dict[str, list[str]] = {}
    for path in sorted(get_settings().manifests_dir.glob("*.yaml")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            manifests[Path(path.name)] = spec.MANIFEST.validate_python(
                yaml.load(path.read_text(), Loader=check.UniqueKeyLoader)
            )
        except pydantic.ValidationError as error:
            problems[path.name] = check.list_shape_refusals(error)
        except RecursionError:
            problems[path.name] = ["The file has too many levels."]
        except yaml.YAMLError as error:
            problems[path.name] = [" ".join(str(error).split())]
        except UnicodeDecodeError:
            continue
    check.register_named_services(manifests)
    manifests.update(check.read_service_watchers(manifests))
    if manifests:
        data_dir = get_settings().data_dir
        installation = check.Installation(
            manifests, lint=False, package_folders=list_folders(data_dir, read_record(data_dir))
        )
        for refusal in installation.list_refusals():
            name, _, message = refusal.partition(": ")
            if not Path(name).is_absolute():
                problems.setdefault(name, []).append(message)
    return {str(path): part for path, part in manifests.items()}, problems


async def read_manifests() -> dict[str, spec.Manifest]:
    """The manifests of ``read_folder``. The check of each file takes long enough to block
    the other requests, so it runs in a thread."""
    manifests, _ = await asyncio.to_thread(read_folder)
    return manifests


def get_identity(text: str) -> tuple[str | None, str | None]:
    """The ``kind`` and the ``name`` that ``text`` gives, with no check of the text. Each is
    ``None`` when the text does not give it."""
    try:
        root = yaml.compose(text, Loader=check.UniqueKeyLoader)
    except (RecursionError, yaml.YAMLError):
        # The two keys are at the top of a file, so a problem below them does not hide them.
        fields = dict(re.findall(r"""^(kind|name):[ \t]+["']?([\w-]+)""", text, re.MULTILINE))
    else:
        fields = {}
        if root and root.id == "mapping":
            for key, value in root.value:
                if key.value in ("kind", "name") and value.id == "scalar":
                    fields[key.value] = value.value
    return fields.get("kind"), fields.get("name")


def get_identities(files: Iterable[str]) -> dict[str, tuple[str | None, str | None]]:
    """The kind and the name that each file of ``files`` gives, by file name."""
    return {file: get_identity(get_file(file).read_text()) for file in files}


def list_files() -> list[dict]:
    """Each Workflow file by file name, then each workflow whose file is deleted.
    An invalid file appears only if it names a workflow that this process runs.
    Each entry has three keys.

    ``file`` is the name of the file, or ``None`` when the folder no longer has it.

    ``state`` compares the file with the workflow that this process loaded when it
    started. ``loaded``: the two are the same. ``new``: the process loaded no workflow
    of this name. ``changed``: the fingerprints differ, so the next start cancels the
    live runs. ``removed``: the folder no longer has the file. ``invalid``: the file is
    invalid.

    ``workflow`` is the workflow that this process runs, or else the workflow of the
    file."""
    manifests, problems = read_folder()
    step_files = {
        manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Step"
    }
    loaded = {
        workflow.kind: workflow
        for workflow in registry.workflow_registry.all()
        # A workflow of a Watcher file and a class of Python have no Workflow file.
        if workflow.manifest
    }
    files = []
    for file_name, manifest in manifests.items():
        if file_name in problems:
            continue
        if manifest.kind == "Workflow" and manifest.name in loaded:
            running = loaded[manifest.name]
            is_changed = manifest.get_fingerprint(step_files) != running._fingerprint
            state = "changed" if is_changed else "loaded"
            files.append({"file": file_name, "workflow": running.manifest, "state": state})
        elif manifest.kind == "Workflow":
            files.append({"file": file_name, "workflow": manifest, "state": "new"})
    for file_name, (kind, name) in get_identities(problems).items():
        # A broken file can hide its kind. The name of a loaded workflow then tells it.
        if name in loaded and (not kind or kind == "Workflow"):
            files.append({"file": file_name, "workflow": loaded[name].manifest, "state": "invalid"})
    files.sort(key=lambda file: file["file"])
    names = {file["workflow"].name for file in files}
    return files + [
        {"file": None, "workflow": workflow.manifest, "state": "removed"}
        for name, workflow in loaded.items()
        if name not in names
    ]


def get_file(file_name: str) -> Path:
    """The path of the file ``file_name`` of the folder. The name comes from a browser, so
    it only picks a file that the folder has."""
    for path in get_settings().manifests_dir.glob("*.yaml"):
        if path.name == file_name and not path.is_symlink() and path.is_file():
            return path
    raise ObjectNotFound("Manifest file", {"name": file_name})


def get_watcher_file(name: str) -> Path:
    """The path of the file of the watcher ``name`` that comes with a service. ``read_folder``
    lists such a watcher while its service is on and no file of the folder replaces it.
    The name comes from a browser, so it only picks a watcher of that list."""
    manifests, _ = read_folder()
    for file_name, manifest in manifests.items():
        if Path(file_name).is_absolute() and manifest.name == name:
            return Path(file_name)
    raise ObjectNotFound("Watcher", {"name": name})


def list_replaced_watchers(manifest: spec.Manifest) -> list[str]:
    """The name of each watcher of a service that ``manifest`` replaces as a file of the
    folder. ``check.read_service_watchers`` decides, as when Druks starts."""
    kept_watchers = check.read_service_watchers({Path(f"{manifest.name}.yaml"): manifest})
    return [
        watcher.name
        for path, watcher in check.read_service_watchers({}).items()
        if path not in kept_watchers
    ]


def list_step_files(workflow: spec.Workflow) -> list[str]:
    """The name of each Step file that ``workflow`` uses. Its other ``uses`` steps name a
    Workflow file."""
    manifests, _ = read_folder()
    names = {manifest.name for manifest in manifests.values() if manifest.kind == "Step"}
    return sorted(names & {step.uses for step in workflow.steps})


def get_changed_at(file_name: str) -> datetime:
    return datetime.fromtimestamp(get_file(file_name).stat().st_mtime, UTC)


async def check_workflow(
    text: str, file_name: str | None = None
) -> spec.Workflow | spec.Step | spec.Watcher:
    """The manifest that ``text`` declares, when ``text`` passes the check as the file
    ``file_name`` of the folder, or as a new file with no ``file_name``. A new file can be
    a Watcher file too, such as the copy of a watcher that comes with a service. The check is
    ``druks check manifest`` with no lint, on ``text`` together with the other files. It
    parses a script and runs none.

    Raise ``ManifestError`` with one line for each refusal. A line of ``text`` starts
    with its key, and a line of another file starts with the path of that file. The text
    keeps the kind and the name of its file, because a run has the name as its kind."""
    folder = get_settings().manifests_dir
    kind, name = get_identity(get_file(file_name).read_text()) if file_name else (None, None)
    if kind and kind not in ("Workflow", "Step"):
        raise ManifestError(f"kind: Druks cannot edit a {kind} file here. Change it on the server.")
    with tempfile.TemporaryDirectory() as staging:
        # The check reads a given file in place of the installed file of its name. The
        # name of a new file has no ``.yaml``, so it is in place of no installed file.
        given = Path(staging) / (file_name or "new")
        given.write_text(text, encoding="utf-8")
        try:
            # A new installation has no folder until its first workflow is saved.
            installed = folder if folder.is_dir() else None
            checked = await asyncio.to_thread(check.check_manifests, [given], installed)
        except ManifestError as error:
            raise ManifestError(str(error).replace(f"{given}: ", "")) from error
    manifest = checked[given]
    kinds = ("Workflow", "Step") if file_name else ("Workflow", "Step", "Watcher")
    if manifest.kind not in kinds:
        raise ManifestError(
            f"kind: Write a {' or '.join(kinds)} file. Install other files on the server."
        )
    if kind and manifest.kind != kind:
        raise ManifestError(f"kind: The file {file_name} has the kind '{kind}'. Keep this kind.")
    if name and manifest.name != name:
        raise ManifestError(
            f"name: The file {file_name} holds the {manifest.kind.lower()} '{name}'. "
            f"Write 'name: {name}'."
        )
    return manifest


def replace_name(text: str, name: str) -> str:
    """``text``, a file that gives a name, with ``name`` in its place. Each other character
    stays, so the comments and the order of the file stay too."""
    try:
        root = yaml.compose(text, Loader=check.UniqueKeyLoader)
    except (yaml.YAMLError, RecursionError) as error:
        raise ManifestError("Fix the YAML before you duplicate the workflow.") from error
    key, value = next(entry for entry in root.value if entry[0].value == "name")
    start = value.start_mark.index
    if start < key.end_mark.index:
        raise ManifestError("Write the value of 'name' here. Remove its alias.")
    return text[:start] + name + text[value.end_mark.index :]


def list_problems(text: str, error: ManifestError) -> list[dict]:
    """Each refusal of ``error`` for the manifest file ``text``, with the path and the line of
    the key that it starts with. A refusal of YAML has the line that YAML names, and a refusal
    of a key that the file does not have, or of another file, has no line."""
    try:
        root = yaml.compose(text, Loader=check.UniqueKeyLoader)
    # ``compose`` goes one level deeper for each value inside another, so a text with
    # too many levels stops it.
    except (yaml.YAMLError, RecursionError):
        root = None
    problems = []
    folder = f"{get_settings().manifests_dir}/"
    for refusal in str(error).splitlines():
        # The path of the file that the check read is no help to the person.
        refusal = re.sub(r' in "[^"]*",', "", refusal)
        named = re.match(r"([\w.-]+): ", refusal)
        marks = re.findall(r"line (\d+)", refusal)
        # A refusal of another file of the folder starts with its path, and its line is not
        # a line of ``text``.
        is_own = not refusal.startswith(folder)
        line = int(marks[-1]) if marks and not named and is_own else None
        node = root if named else None
        for part in named.group(1).split(".") if node else []:
            if node.id == "mapping":
                found = [(key, value) for key, value in node.value if key.value == part]
            else:
                found = [
                    (item, item) for index, item in enumerate(node.value) if str(index) == part
                ]
            if not found:
                break
            key, node = found[0]
            line = key.start_mark.line + 1
            if node.id == "scalar":
                break
        path = named.group(1) if named and is_own else None
        problems.append({"line": line, "path": path, "message": refusal.removeprefix(folder)})
    return problems


def write_file(target: Path, text: str) -> None:
    """Put ``text`` in the file ``target`` in one step, so that a crash leaves the old
    file or the new file, and never a part of one. The partial file is in the folder of
    ``target``, because a rename is one step only on one filesystem. Its name does not
    end in ``.yaml``, so no check reads it. Call this off the event loop: the lock of
    the folder renews only while the loop runs."""
    partial = target.with_name(f"{target.name}.tmp")
    with partial.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(partial, target)


async def create_file(text: str) -> str:
    """Put ``text`` in the folder as the new file ``<name>.yaml``, when it passes
    ``check_workflow``, and return the name of the file. Raise ``ManifestError`` also when
    the file is a watcher with ``run``, or when the folder has a file of that name. The
    code of ``run`` runs inside Druks, where it can reach the database and the vault, so
    only an operator installs it."""
    folder = get_settings().manifests_dir
    async with lock(FOLDER_LOCK):
        manifest = await check_workflow(text)
        if manifest.kind == "Watcher" and manifest.run:
            raise ManifestError(
                "run: Druks cannot save a watcher with 'run' here. Write the watcher with "
                "'call', or install it on the server."
            )
        target = folder / f"{manifest.name}.yaml"
        if target.exists():
            raise ManifestError(
                f"name: The folder has a file {target.name} already, and Druks gives "
                f"the file of the {manifest.kind.lower()} '{manifest.name}' that name. Give "
                f"the {manifest.kind.lower()} another name, or remove {target.name} from the "
                "folder."
            )
        await asyncio.to_thread(write_file, target, text)
    return target.name


async def update_file(file_name: str, text: str, changed_at: datetime) -> None:
    """Replace the file ``file_name`` of the folder with ``text``, when it passes
    ``check_workflow``. Raise ``ManifestError`` when the file changed after
    ``changed_at``, the time that its reader got with it."""
    async with lock(FOLDER_LOCK):
        if get_changed_at(file_name) != changed_at:
            raise ManifestError(
                "The file changed after you opened it. Copy your text, open the file "
                "again, and put your change in the new text."
            )
        await check_workflow(text, file_name)
        await asyncio.to_thread(write_file, get_file(file_name), text)


async def remove_file(file_name: str) -> None:
    """Remove the file ``file_name`` from the folder. Raise ``ManifestError`` when the
    other files do not pass the check without it. An invalid file is removed with no
    check, because the folder does not pass the check while it is there."""
    folder = get_settings().manifests_dir
    async with lock(FOLDER_LOCK):
        path = get_file(file_name)
        kind, _ = get_identity(path.read_text())
        if kind and kind != "Workflow":
            raise ManifestError("kind: Delete only a Workflow file here.")
        _, problems = await asyncio.to_thread(read_folder)
        if file_name not in problems:
            others = [
                other
                for other in sorted(folder.glob("*.yaml"))
                if other != path and not other.is_symlink()
            ]
            await asyncio.to_thread(check.check_manifests, others)
        path.unlink()
