"""The Workflow files of the manifests folder, as an admin reads and changes them on the
Workflows page. Druks loads a file only when it starts, so the folder can differ from
the workflows that this process runs."""

import asyncio
import os
import re
import tempfile
from pathlib import Path

import pydantic
import yaml

from druks import registry
from druks.exceptions import ObjectNotFound
from druks.locks import lock
from druks.settings import get_settings

from . import spec
from .check import UniqueKeyLoader, check_manifests
from .exceptions import ManifestError

# A save and a remove each check the folder and then change it, so one runs at a time.
FOLDER_LOCK = "manifests"


def read_folder() -> tuple[dict[str, spec.Manifest], list[str]]:
    """The manifest of each file of the folder that has the shape of its kind, by file
    name. Then the name of each invalid file that an admin can correct on the Workflows
    page: its YAML does not parse, or it gives no kind, or it gives the kind Workflow. A
    file that is no UTF-8 text is in neither, because no editor holds it."""
    manifests = {}
    invalid = []
    for path in sorted(get_settings().manifests_dir.glob("*.yaml")):
        try:
            manifests[path.name] = spec.MANIFEST.validate_python(
                yaml.load(path.read_text(), Loader=UniqueKeyLoader)
            )
        except pydantic.ValidationError as error:
            # The first place of a refusal inside a file is its kind.
            if error.errors()[0]["loc"][:1] in ((), ("Workflow",)):
                invalid.append(path.name)
        except (RecursionError, yaml.YAMLError):
            invalid.append(path.name)
        except UnicodeDecodeError:
            continue
    return manifests, invalid


def read_declared_name(path: Path) -> str:
    """The ``name`` that the file at ``path`` gives, with no check of the file, or an
    empty name. An invalid file can still name the workflow that Druks loaded from it."""
    try:
        return str(yaml.load(path.read_text(), Loader=UniqueKeyLoader)["name"])
    except (RecursionError, yaml.YAMLError, TypeError, KeyError):
        return ""


def list_files() -> list[dict]:
    """Each file of the folder that the Workflows page shows, by file name: each Workflow
    file and each invalid file of ``read_folder``. Then each workflow that this process
    loaded from a file that the folder no longer has. Each has three keys.

    ``file`` is the name of the file, and is empty when the folder no longer has it.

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
        if manifest.kind == "Workflow" and manifest.name in loaded:
            running = loaded[manifest.name]
            same = manifest.get_fingerprint(step_files) == running._fingerprint
            state = "loaded" if same else "changed"
            files.append({"file": file_name, "workflow": running.manifest, "state": state})
        elif manifest.kind == "Workflow":
            files.append({"file": file_name, "workflow": manifest, "state": "new"})
    for file_name in invalid:
        name = read_declared_name(folder / file_name)
        workflow = loaded[name].manifest if name in loaded else None
        files.append({"file": file_name, "workflow": workflow, "state": "invalid"})
    files.sort(key=lambda file: file["file"])
    names = {file["workflow"].name for file in files if file["workflow"]}
    return files + [
        {"file": None, "workflow": workflow.manifest, "state": "removed"}
        for name, workflow in loaded.items()
        if name not in names
    ]


def get_file(file_name: str) -> dict:
    """The file ``file_name`` of the folder, as ``list_files`` gives it. Raise
    ``ObjectNotFound`` when the Workflows page shows no file of this name."""
    for file in list_files():
        if file["file"] == file_name:
            return file
    raise ObjectNotFound("Workflow file", {"name": file_name})


def read_file(file_name: str) -> str:
    """The text of the file ``file_name`` of the folder, which ``get_file`` finds."""
    file = get_file(file_name)
    return (get_settings().manifests_dir / file["file"]).read_text()


async def check_workflow(text: str, file_name: str = "") -> spec.Workflow:
    """The workflow that ``text`` declares, when ``text`` passes the check as the file
    ``file_name`` of the folder, or as a new file with no ``file_name``. The check is
    ``druks check manifest`` with no lint, on ``text`` together with the other files.

    Raise ``ManifestError`` with one line for each refusal. A line of ``text`` starts
    with its key, and a line of another file starts with the path of that file."""
    folder = get_settings().manifests_dir
    with tempfile.TemporaryDirectory() as staging:
        # The check reads a given file in place of the installed file of its name. The
        # name of a new file has no ``.yaml``, so it is in place of no installed file.
        given = Path(staging) / (file_name or "new")
        given.write_text(text, encoding="utf-8")
        try:
            checked = await asyncio.to_thread(check_manifests, [given], folder)
        except ManifestError as error:
            raise ManifestError(str(error).replace(f"{given}: ", "")) from error
    workflow = checked[given]
    if workflow.kind != "Workflow":
        raise ManifestError(
            f"kind: The Workflows page saves only a Workflow file, and this file has "
            f"the kind '{workflow.kind}'. Write a Workflow file here. Copy a file of "
            "another kind to the manifests folder."
        )
    return workflow


def list_problems(text: str, error: ManifestError) -> list[dict]:
    """Each refusal of ``error`` for the Workflow file ``text``, with the line of the key
    that it starts with. A refusal of YAML has the line that YAML names, and a refusal
    of a key that the file does not have, or of another file, has no line."""
    try:
        root = yaml.compose(text, Loader=UniqueKeyLoader)
    # ``compose`` goes one level deeper for each value inside another, so a text with
    # too many levels stops it.
    except (yaml.YAMLError, RecursionError):
        root = None
    problems = []
    folder = str(get_settings().manifests_dir)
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
        problems.append({"line": line, "message": refusal})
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
    """Put ``text`` in the folder as the file ``<name>.yaml`` of a new workflow, when it
    passes ``check_workflow``, and return the name of the file. Raise ``ManifestError``
    also when the folder has a file of that name."""
    folder = get_settings().manifests_dir
    async with lock(FOLDER_LOCK):
        # The first workflow of an installation makes the folder.
        folder.mkdir(exist_ok=True)
        workflow = await check_workflow(text)
        target = folder / f"{workflow.name}.yaml"
        if target.exists():
            raise ManifestError(
                f"name: The folder has a file {target.name} already, and Druks gives "
                f"the file of the workflow '{workflow.name}' that name. Give the "
                f"workflow another name, or remove {target.name} from the folder."
            )
        await asyncio.to_thread(write_file, target, text)
    return target.name


async def update_file(file_name: str, text: str) -> None:
    """Replace the file ``file_name`` of the folder with ``text``, when it passes
    ``check_workflow``. Raise ``ManifestError`` also when ``text`` gives another name
    to the workflow of the file, as ``list_files`` finds that workflow."""
    async with lock(FOLDER_LOCK):
        kept = get_file(file_name)["workflow"]
        workflow = await check_workflow(text, file_name)
        if kept and workflow.name != kept.name:
            raise ManifestError(
                f"name: The file {file_name} holds the workflow '{kept.name}', and each "
                f"run of it has that name as its kind. Write 'name: {kept.name}'. To "
                "give a workflow another name, make a new workflow."
            )
        await asyncio.to_thread(write_file, get_settings().manifests_dir / file_name, text)


async def remove_file(file_name: str) -> None:
    """Remove the file ``file_name`` from the folder. Raise ``ManifestError`` when the
    other files do not pass the check without it. An invalid file is removed with no
    check, because the folder does not pass the check while it is there."""
    folder = get_settings().manifests_dir
    async with lock(FOLDER_LOCK):
        file = get_file(file_name)
        path = folder / file["file"]
        if file["state"] != "invalid":
            others = [other for other in sorted(folder.glob("*.yaml")) if other != path]
            await asyncio.to_thread(check_manifests, others)
        path.unlink()
