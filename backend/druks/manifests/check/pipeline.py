import inspect
import pkgutil
from collections.abc import Iterator
from pathlib import Path

from druks import registry, services
from druks.manifests import spec
from druks.manifests.exceptions import ManifestError, Refusal
from druks.manifests.files import AgentFile, ManifestFile, WatcherFile
from druks.settings import list_disabled_services

from .installation import Installation


def register_named_services(manifests: spec.ManifestSet) -> list[Refusal]:
    """Import each service of ``druks.services`` that a file names, with its webhooks, so
    that a file needs no table in druks.toml for it. A service that druks.toml turns off
    stays out. So does one whose slug an app or a Service file has, because the name then
    means that service. Return a refusal for each service whose library is not installed."""
    refusals = []
    slugs = {info.name for info in pkgutil.iter_modules(services.__path__) if info.ispkg}
    slugs -= {service.slug for service in registry.service_registry.declared()}
    slugs -= manifests.services.keys()
    slugs -= list_disabled_services()
    for path, manifest in manifests.items():
        for slug in sorted(slugs & manifest.list_named_services()):
            try:
                registry.autodiscover(f"{services.__name__}.{slug}")
            except ModuleNotFoundError as error:
                reason = (
                    f"The service '{slug}' needs the package '{error.name}', which is not "
                    f"installed. Install druks[{slug}]."
                )
                refusals.append(Refusal(reason, path=path))
    return refusals


def read_service_watchers(manifests: spec.ManifestSet) -> list[WatcherFile]:
    """The file of each watcher that comes with a service, unless a file of ``manifests`` takes
    the name or the event of the watcher."""
    disabled_slugs = list_disabled_services()
    watchers = []
    for service in registry.service_registry.declared():
        if service.slug in disabled_slugs or not service.__module__.startswith("druks.services."):
            continue
        folder = Path(inspect.getfile(service)).parent / "watchers"
        for path in ManifestFile.list_paths(folder):
            file = ManifestFile.load(path)
            if file.refusals:
                raise ManifestError(refusals=file.joint_refusals)
            if not file.is_replaced_in(manifests):
                watchers.append(file)
    return watchers


def find_service_watchers(
    manifests: spec.ManifestSet,
) -> tuple[list[WatcherFile], list[Refusal]]:
    """The watchers that come with the services of an installation with ``manifests``, and the
    refusals of ``register_named_services``. A service counts when a file names it, so Druks
    imports those services first."""
    refusals = register_named_services(manifests)
    return read_service_watchers(manifests), refusals


def check_files(files: list[ManifestFile], lint: bool = False) -> spec.ManifestSet:
    """Check ``files`` together as one installation, and return what each one declares, with
    the watchers that come with the services. One ``ManifestError`` holds every refusal of
    every file. The check resolves the names and parses the scripts only when each file has
    the right shape. ``lint`` is the one of ``check_manifests``."""
    refusals = [refusal for file in files for refusal in file.joint_refusals]
    readable = {file.path: file for file in files if file.manifest}
    agents = {path: file for path, file in readable.items() if not file.shares_names}
    refusals += AgentFile.list_double_refusals(agents.values())
    manifests = spec.ManifestSet(
        {path: file.manifest for path, file in readable.items() if path not in agents}
    )
    if not refusals:
        watchers, refusals = find_service_watchers(manifests)
        # A set keeps the indexes that it gave before, so a new one holds the watchers.
        manifests = spec.ManifestSet(manifests | {file.path: file.manifest for file in watchers})
    if not refusals:
        refusals = Installation(manifests, lint=lint).list_refusals()
    if refusals:
        raise ManifestError(refusals=refusals)
    return spec.ManifestSet(manifests | {path: file.manifest for path, file in agents.items()})


def check_change(
    files: list[ManifestFile], before: list[ManifestFile], edited: Path | None = None
) -> tuple[spec.ManifestSet, list[Refusal]]:
    """``check_files`` for ``files``, which take the place of ``before``. Return what each
    right file declares, and the refusals that stay. Raise ``ManifestError`` only for the
    refusals that ``before`` does not have, and for each refusal of the file ``edited``."""
    known = set()
    kept = []
    right = files
    for refusals in list_refusals_in_turns(files):
        if not kept:
            first, *hidden = [*list_refusals_in_turns(before)] or [[]]
            known.update(first)
            # A later turn has no refused file, so it says that nothing has the name of that
            # file. This is a new problem when no file of ``files`` has the name either.
            gone = list_identities(before) - list_identities(files)
            for turn in hidden:
                known.update(leave_out_names(turn, gone))
        new = [
            refusal
            for refusal in refusals
            if refusal not in known or (edited and refusal.path == edited)
        ]
        if new:
            raise ManifestError(refusals=new)
        left_out = list_identities(files) - list_identities(right)
        kept += leave_out_names(refusals, left_out)
        right = leave_out_refused(right, refusals)
    return check_files(right), kept


def list_refusals_in_turns(files: list[ManifestFile]) -> Iterator[list[Refusal]]:
    """The refusals of ``files``, then those that the refused files hid, until the rest is
    right. A file with the wrong shape hides the problems of the others, because the check
    resolves the names only when each file has the right shape."""
    while True:
        try:
            check_files(files)
        except ManifestError as error:
            refusals = error.refusals
        else:
            return
        yield refusals
        right = leave_out_refused(files, refusals)
        if len(right) == len(files):
            return
        files = right


def list_identities(files: list[ManifestFile]) -> set[tuple[str | None, str]]:
    """The type and the name that each file gives, also a file with the wrong shape. A file of
    another type with the same name does not take its place."""
    return {(file.type_name, file.name) for file in files if file.name}


def leave_out_names(
    refusals: list[Refusal], identities: set[tuple[str | None, str]]
) -> list[Refusal]:
    return [
        refusal
        for refusal in refusals
        if not any(f"'{name}'" in refusal.reason for _, name in identities)
    ]


def leave_out_refused(files: list[ManifestFile], refusals: list[Refusal]) -> list[ManifestFile]:
    refused = {refusal.path for refusal in refusals}
    return [file for file in files if file.path not in refused]


def check_manifests(
    paths: list[Path],
    installation: Path | None = None,
    lint: bool = False,
    installed: list[ManifestFile] | None = None,
) -> spec.ManifestSet:
    """Check the given manifest files together with the files of the folder
    ``installation``, or with the files ``installed``, as one installation, and return each
    file as the check read it. A given file replaces an installed file with the same file
    name. The check reads every file before it raises, so one ``ManifestError`` holds every
    refusal of every file. It resolves the names and parses the scripts only when each file
    has the right shape. With ``lint``, a finding of ruff or shellcheck in a script is a
    refusal too."""
    given = {path.name for path in paths}
    files = [file for file in installed or [] if file.path.name not in given]
    if installation:
        if not installation.is_dir():
            # Beside the refusals of the given files, so that the author gets all of them.
            refusal = Refusal("The folder does not exist.")
            files.append(ManifestFile(path=installation, refusals=[refusal]))
        found = ManifestFile.list_paths(installation)
        paths = [*(path for path in found if path.name not in given), *paths]
    files += [ManifestFile.load(path) for path in paths]
    return check_files(files, lint=lint)
