"""The files of the manifests folder, as an admin reads and changes them on the Workflows
page. Druks loads a file only when it starts, so the folder can differ from what this
process runs."""

import asyncio
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pydantic
import yaml

from druks import registry
from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.settings import get_settings

from . import spec
from .check import Installation, UniqueKeyLoader, check_manifests
from .exceptions import ManifestError

# A save and a remove each check the folder and then change it, so one runs at a time.
FOLDER_LOCK = "manifests"


def read_folder() -> tuple[dict[str, spec.Manifest], dict[str, int]]:
    """The manifest of each file that has the shape of its kind, by file name. Then the
    number of problems of each invalid file, by file name. A file with the right shape is
    invalid too when a name in it is taken or points to nothing. A file that is no UTF-8
    text is in neither, because no editor holds it."""
    manifests = {}
    problems = {}
    for path in sorted(get_settings().manifests_dir.glob("*.yaml")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            manifests[path.name] = spec.MANIFEST.validate_python(
                yaml.load(path.read_text(), Loader=UniqueKeyLoader)
            )
        except pydantic.ValidationError as error:
            problems[path.name] = error.error_count()
        except (RecursionError, yaml.YAMLError):
            problems[path.name] = 1
        except UnicodeDecodeError:
            continue
    if manifests:
        installation = Installation(
            {Path(name): part for name, part in manifests.items()}, lint=False
        )
        for refusal in installation.list_refusals():
            name = refusal.partition(": ")[0]
            problems[name] = problems.get(name, 0) + 1
    return manifests, problems


def get_identity(text: str) -> tuple[str | None, str | None]:
    """The ``kind`` and the ``name`` that ``text`` gives, with no check of the text. Each is
    ``None`` when the text does not give it."""
    try:
        root = yaml.compose(text, Loader=UniqueKeyLoader)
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


def list_files() -> list[dict]:
    """Each file of the folder that the Workflows page shows, by file name: each Workflow
    file, and each invalid file that gives the kind Workflow or no kind. Then each
    workflow that this process loaded from a file that the folder no longer has. Each has
    three keys.

    ``file`` is the name of the file, or ``None`` when the folder no longer has it.

    ``state`` compares the file with the workflow that this process loaded when it
    started. ``loaded``: the two are the same. ``new``: the process loaded no workflow
    of this name. ``changed``: the fingerprints differ, so the next start cancels the
    live runs. ``removed``: the folder no longer has the file. ``invalid``: the file is
    invalid.

    ``workflow`` is the workflow that this process runs, or else the workflow of the
    file. It is empty for an invalid file that names no workflow that this process
    runs."""
    folder = get_settings().manifests_dir
    manifests, invalid = read_folder()
    step_files = {
        manifest.name: manifest for manifest in manifests.values() if manifest.kind == "Step"
    }
    loaded = {
        workflow.kind: workflow
        for workflow in registry.workflow_registry.all()
        # A workflow of a Watcher file and a class of Python have no Workflow file.
        if "manifest" in vars(workflow)
    }
    files = []
    for file_name, manifest in manifests.items():
        if file_name in invalid:
            continue
        if manifest.kind == "Workflow" and manifest.name in loaded:
            running = loaded[manifest.name]
            same = manifest.get_fingerprint(step_files) == running._fingerprint
            state = "loaded" if same else "changed"
            files.append({"file": file_name, "workflow": running.manifest, "state": state})
        elif manifest.kind == "Workflow":
            files.append({"file": file_name, "workflow": manifest, "state": "new"})
    for file_name in invalid:
        kind, name = get_identity((folder / file_name).read_text())
        if kind and kind != "Workflow":
            continue
        workflow = loaded[name].manifest if name in loaded else None
        files.append({"file": file_name, "workflow": workflow, "state": "invalid"})
    files.sort(key=lambda file: file["file"])
    names = {file["workflow"].name for file in files if file["workflow"]}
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


def list_step_files(workflow: spec.Workflow) -> list[str]:
    """The name of each Step file that ``workflow`` uses. Its other ``uses`` steps name a
    Workflow file."""
    manifests, _ = read_folder()
    names = {manifest.name for manifest in manifests.values() if manifest.kind == "Step"}
    return sorted(names & {step.uses for step in workflow.steps})


def get_changed_at(file_name: str) -> datetime:
    return datetime.fromtimestamp(get_file(file_name).stat().st_mtime, UTC)


async def check_workflow(text: str, file_name: str | None = None) -> spec.Workflow | spec.Step:
    """The manifest that ``text`` declares, when ``text`` passes the check as the file
    ``file_name`` of the folder, or as a new file with no ``file_name``. The check is
    ``druks check manifest`` with no lint, on ``text`` together with the other files.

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
            checked = await asyncio.to_thread(check_manifests, [given], folder)
        except ManifestError as error:
            raise ManifestError(str(error).replace(f"{given}: ", "")) from error
    manifest = checked[given]
    if manifest.kind not in ("Workflow", "Step"):
        raise ManifestError(
            "kind: Write a Workflow or Step file. Install other files on the server."
        )
    if kind and manifest.kind != kind:
        raise ManifestError(f"kind: The file {file_name} has the kind '{kind}'. Keep this kind.")
    if name and manifest.name != name:
        raise ManifestError(
            f"name: The file {file_name} holds the {manifest.kind.lower()} '{name}'. "
            f"Write 'name: {name}'."
        )
    return manifest


def replace_value(text: str, field: str, replacement: str) -> str:
    """``text`` with ``replacement`` as the value of its top-level key ``field``. Each other
    character stays, so the comments and the order of the file stay too."""
    try:
        root = yaml.compose(text, Loader=UniqueKeyLoader)
        yaml.load(text, Loader=UniqueKeyLoader)
    except (yaml.YAMLError, RecursionError) as error:
        raise ManifestError("Fix the YAML before you change the workflow.") from error
    if not root or root.id != "mapping":
        raise ManifestError("Write a workflow before you change it.")
    for key, value in root.value:
        if key.value != field:
            continue
        start = value.start_mark.index
        end = value.end_mark.index
        if start < key.end_mark.index:
            raise ManifestError(f"Write the value of '{field}' here. Remove its alias.")
        if value.id != "scalar" and not value.flow_style:
            # YAML ends a block at the next key, after the comments between the two.
            end = max(
                token.end_mark.index
                for token in yaml.scan(text, Loader=UniqueKeyLoader)
                if start <= token.start_mark.index < end and token.id != "<block end>"
            )
        if text[:start].endswith(":"):
            replacement = " " + replacement
        return text[:start] + replacement + text[end:]
    if root.flow_style:
        start = root.start_mark.index + 1
        return text[:start] + f"{field}: {replacement}, " + text[start:]
    start = root.start_mark.index
    newline = "\r\n" if "\r\n" in text else "\n"
    indent = " " * root.start_mark.column
    return text[:start] + f"{field}: {replacement}{newline}{indent}" + text[start:]


def list_problems(text: str, error: ManifestError) -> list[dict]:
    """Each refusal of ``error`` for the manifest file ``text``, with the line of the key
    that it starts with. A refusal of YAML has the line that YAML names, and a refusal
    of a key that the file does not have, or of another file, has no line."""
    try:
        root = yaml.compose(text, Loader=UniqueKeyLoader)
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
        problems.append({"line": line, "message": refusal.removeprefix(folder)})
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
    the folder has a file of that name."""
    folder = get_settings().manifests_dir
    async with lock(FOLDER_LOCK):
        # The first workflow of an installation makes the folder.
        folder.mkdir(exist_ok=True)
        manifest = await check_workflow(text)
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


async def update_file(file_name: str, text: str) -> None:
    """Replace the file ``file_name`` of the folder with ``text``, when it passes
    ``check_workflow``."""
    async with lock(FOLDER_LOCK):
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
        _, invalid = await asyncio.to_thread(read_folder)
        if file_name not in invalid:
            others = [
                other
                for other in sorted(folder.glob("*.yaml"))
                if other != path and not other.is_symlink()
            ]
            await asyncio.to_thread(check_manifests, others)
        path.unlink()
