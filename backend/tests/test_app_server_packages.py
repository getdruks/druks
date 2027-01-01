"""The Python packages that an install takes from a Git repository."""

import asyncio
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from druks.app_server import constants
from druks.app_server.exceptions import InstallError
from druks.app_server.install import packages
from druks.app_server.install.packages import PackageRecord

# A build backend with no dependency, so that the build uses no network.
BACKEND = """
import json, zipfile
from pathlib import Path

PROJECT = json.loads(Path("project.json").read_text())
NAME = f"{PROJECT['name']}-1.0"


def build_wheel(folder, config_settings=None, metadata_directory=None):
    metadata = ["Metadata-Version: 2.1", f"Name: {PROJECT['name']}", "Version: 1.0"]
    metadata += [f"Requires-Dist: {need}" for need in PROJECT["needs"]]
    tags = ["Wheel-Version: 1.0", "Root-Is-Purelib: true", "Tag: py3-none-any"]
    files = {
        **{str(path): path.read_text() for path in Path(PROJECT["name"]).rglob("*.*")},
        f"{NAME}.dist-info/entry_points.txt": PROJECT["entry_points"],
        f"{NAME}.dist-info/METADATA": "\\n".join(metadata) + "\\n",
        f"{NAME}.dist-info/WHEEL": "\\n".join(tags) + "\\n",
    }
    record = f"{NAME}.dist-info/RECORD"
    files[record] = "".join(f"{name},,\\n" for name in [*files, record])
    with zipfile.ZipFile(Path(folder) / f"{NAME}-py3-none-any.whl", "w") as wheel:
        for name, text in files.items():
            wheel.writestr(zipfile.ZipInfo(name), text)
    return f"{NAME}-py3-none-any.whl"
"""
PROJECT = """\
[build-system]
requires = []
build-backend = "backend"
backend-path = ["."]
"""
ROUTES = """\
from fastapi import APIRouter

router = APIRouter()


@router.get("/greeting")
async def read_greeting() -> str:
    return {greeting!r}
"""

# The example of the docs of a Service file and its watcher, with the cron of a test.
ORDERS_SERVICE = """\
apiVersion: druks/v1
kind: Service
name: acme_orders
host: orders.acme.example
secrets:
  - name: api_key
    label: API key
    header: X-Api-Key
"""
ORDERS_WATCHER = """\
apiVersion: druks/v1
kind: Watcher
name: acme-new-orders
watches: acme_orders
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: acme_orders.order_created
  label: A new order arrives
  fields: [order_id, customer, url]
run: |
  async def poll(orders, position):
      page = await orders.request("GET", "/orders", params={"after": position} if position else {})
      return page["cursor"], page["orders"]
"""
INIT_DB = """
import sys
from druks import cli, database

# The load of the apps comes before this.
cli.run_migrations = database.run_migrations = print
sys.argv = ["druks", "init-db"]
cli.main()
"""


def run_git(repository: Path, *arguments: str) -> str:
    author = ("-c", "user.name=Ada", "-c", "user.email=ada@example.com")
    return subprocess.run(
        ["git", *author, *arguments], cwd=repository, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit_package(repository: Path, greeting: str, dependencies: list[str] | None = None) -> str:
    """Commit the package ``acme_guests``, whose route answers ``greeting``, and return the
    id of the commit."""
    files = {"__init__.py": "", "routes.py": ROUTES.format(greeting=greeting)}
    return commit_files(repository, "acme_guests", files, dependencies=dependencies)


def commit_files(
    repository: Path,
    package: str,
    files: dict[str, str],
    *,
    dependencies: list[str] | None = None,
    entry_points: str = "",
) -> str:
    """Commit ``package`` with exactly ``files``, and return the id of the commit."""
    if not repository.exists():
        repository.mkdir()
        run_git(repository, "init", "--quiet")
    shutil.rmtree(repository / package, ignore_errors=True)
    project = {
        "name": package,
        "needs": ["druks", *(dependencies or [])],
        "entry_points": entry_points,
    }
    texts = {f"{package}/{name}": text for name, text in files.items()} | {
        "pyproject.toml": PROJECT,
        "backend.py": BACKEND,
        "project.json": json.dumps(project),
    }
    for name, text in texts.items():
        (repository / name).parent.mkdir(parents=True, exist_ok=True)
        (repository / name).write_text(text)
    run_git(repository, "add", "--all")
    run_git(repository, "commit", "--quiet", "--message", "A version")
    return run_git(repository, "rev-parse", "HEAD")


def test_only_a_new_commit_changes_the_time_of_a_package(tmp_path):
    def make_record(**commits: str) -> PackageRecord:
        for name in commits:
            module = tmp_path / constants.PACKAGES_FOLDER / name / constants.UNPACKED_FOLDER
            (module / "acme" / name).mkdir(parents=True, exist_ok=True)
        return PackageRecord(
            tmp_path,
            image="",
            packages=[
                {"name": name, "commit": commit, "wheel": name} for name, commit in commits.items()
            ],
            wheels={},
        )

    first = make_record(billing="1", reports="1")
    first.set_code_change_times(make_record())
    second = make_record(billing="1", reports="2")
    second.set_code_change_times(first)

    before, after = (record.read_code_change_times() for record in (first, second))
    # Both packages have the first name ``acme``.
    assert after["acme.billing"] == before["acme.billing"]
    assert after["acme.reports"] > before["acme.reports"]


async def test_the_source_is_the_one_of_the_commit(tmp_path):
    repository = tmp_path / "guests"
    first = commit_package(repository, "Hello")
    commit_package(repository, "Welcome")

    source = await packages.fetch_source(f"file://{repository}", first, "")

    with tarfile.open(fileobj=io.BytesIO(source)) as archive:
        assert "'Hello'" in archive.extractfile("acme_guests/routes.py").read().decode()


async def test_an_older_server_gives_a_commit_that_no_branch_ends_at(tmp_path, monkeypatch):
    repository = tmp_path / "guests"
    first = commit_package(repository, "Hello")
    commit_package(repository, "Welcome")
    config = tmp_path / "gitconfig"
    config.write_text("[protocol]\nversion = 0\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))

    source = await packages.fetch_source(f"file://{repository}", first, "")

    assert b"'Hello'" in source


@pytest.mark.parametrize(
    ("address", "commit", "reason"),
    [
        ("https://git.example/guests", "c0ffee", "is not a full commit id"),
        ("https://git.example/guests", "main" * 10, "is not a full commit id"),
        ("https://ada:key@git.example/guests", "a" * 40, "with no user and no password"),
        ("git@git.example:guests", "a" * 40, "Give the repository as an https:// address"),
    ],
)
async def test_a_wrong_address_or_commit_is_refused(address, commit, reason):
    with pytest.raises(InstallError, match=reason) as refused:
        await packages.fetch_source(address, commit, "")
    assert "key" not in str(refused.value)


async def test_a_commit_that_is_not_there_gives_the_error_of_git(tmp_path):
    repository = tmp_path / "guests"
    commit_package(repository, "Hello")

    with pytest.raises(InstallError, match="Git cannot get the commit aaa.*not our ref"):
        await packages.fetch_source(f"file://{repository}", "a" * 40, "")


async def test_the_token_goes_only_to_the_server_of_the_repository():
    calls = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            calls.append((self.server.server_port, self.headers["Authorization"]))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}{self.path}")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Server)
    other = HTTPServer(("127.0.0.1", 0), Server)
    for each in (server, other):
        threading.Thread(target=each.serve_forever, daemon=True).start()
    try:
        with pytest.raises(InstallError) as refused:
            await packages.fetch_source(
                f"http://127.0.0.1:{server.server_port}/guests", "a" * 40, "secret-key"
            )
    finally:
        for each in (server, other):
            await asyncio.to_thread(each.shutdown)
            each.server_close()

    login = base64.b64encode(b"x-access-token:secret-key").decode()
    assert calls == [(server.server_port, f"Basic {login}")]
    assert "secret-key" not in str(refused.value)


def test_packages_that_are_too_large_are_refused(monkeypatch):
    monkeypatch.setattr(constants, "MAX_PACKAGES_BYTES", 2 * 1024**2)
    packages.check_packages_size([bytes(1024**2), bytes(1024**2)])

    with pytest.raises(InstallError, match="The packages have 3 MB, .* takes at most 2 MB"):
        packages.check_packages_size([bytes(2 * 1024**2), bytes(1024**2)])


@pytest.mark.parametrize("name", ["../acme-1.0-py3-none-any.whl", "acme.txt"])
def test_a_wheel_with_the_name_of_another_path_is_refused(tmp_path, name):
    with pytest.raises(InstallError, match="gave a wheel with the name"):
        PackageRecord.read(tmp_path).save_wheels({name: b""}, None, "v1")
    assert not list(tmp_path.glob("*.whl"))


def test_an_app_server_of_another_image_finds_the_dependencies_again(tmp_path):
    record = PackageRecord.read(tmp_path).save_wheels({"b.whl": b"b"}, None, "v1")

    assert record.is_resolved("v1")
    assert record.read_wheels("v1") == {"b.whl": b"b"}
    assert not record.is_resolved("v2")
    assert record.read_wheels("v2") == {}


def test_only_a_package_that_an_install_added_can_go_away(tmp_path):
    with pytest.raises(InstallError, match="No install added the package acme"):
        PackageRecord.read(tmp_path).without_package("acme")


async def test_a_command_loads_an_app_file_whose_package_only_the_app_server_has(tmp_path):
    """A watcher makes the load import each app, which this Python cannot do here."""
    manifests = tmp_path / "manifests"
    manifests.mkdir()
    (manifests / "guests.yaml").write_text(
        "apiVersion: druks/v1\nkind: App\nname: guests\ndescription: Greets.\npython: acme_guests\n"
    )
    (manifests / "orders.yaml").write_text(ORDERS_SERVICE)
    (manifests / "watcher.yaml").write_text(ORDERS_WATCHER)
    record = PackageRecord(tmp_path, image="", packages=[{"wheel": "a1"}], wheels={"a1": "a.whl"})
    package = record.list_folders()[0] / "acme_guests"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    record.save()
    (tmp_path / "druks.toml").write_text("[apps.field_notes]\nenabled = false\n")

    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", INIT_DB],
        env=os.environ
        | {
            "DRUKS_CONFIG": str(tmp_path / "druks.toml"),
            "DRUKS_DATA_DIR": str(tmp_path),
            "DRUKS_DATABASE_URL": "postgresql+psycopg://localhost/none",
            "DRUKS_APP_SERVER_IMAGE": "the image of Druks",
        },
        capture_output=True,
        text=True,
    )

    assert not done.returncode, done.stderr


@pytest.mark.parametrize(
    "package, has_frontend",
    [("acme.ledger", True), ("acme", False), ("../acme/ledger", False), ("/acme", False)],
)
def test_only_a_package_name_finds_a_frontend(tmp_path, package, has_frontend):
    dist = tmp_path / "acme" / "ledger" / "dist"
    dist.mkdir(parents=True)
    (dist / "entry.js").touch()

    assert packages.find_frontend([tmp_path], package) == (dist if has_frontend else None)
