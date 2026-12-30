from pathlib import Path

from druks.accounts.dependencies import current_account
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.apps import loader
from druks.apps.routes import router
from druks.registry import iter_apps
from druks.testing import asgi_client, configure_app_for_test, make_settings
from fastapi import FastAPI
from fastapi.testclient import TestClient

PEER_LIST = """\
apiVersion: druks/v1
kind: App
name: peer_list
records:
  - name: Peer
    fields:
      - {name: name, type: slug, key: true}
"""


def test_roster_lists_installed_apps_with_subject_types(tmp_path: Path):
    with TestClient(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        roster = {entry["name"]: entry for entry in client.get("/api/apps").json()}

    software_factory = roster["software_factory"]
    assert software_factory["builtin"] is False
    assert "work_item" in software_factory["subjectTypes"]
    assert software_factory["hasFrontend"] is False
    # Software Factory's pages are React, so its tabs live in its frontend.
    assert software_factory["navigation"] == []
    assert software_factory["icon"]
    field_notes = roster["field_notes"]
    assert field_notes["subjectTypes"] == ["note", "repository"]
    # Derived from the landing page the app declares, labelled by that page.
    assert field_notes["navigation"] == [["/field_notes", "notes"]]


async def test_the_roster_says_which_app_druks_made_from_an_app_file(manifests, declared_services):
    (manifests / "peer-list.yaml").write_text(PEER_LIST)
    loader.load_installed_apps()
    api = FastAPI()
    api.include_router(router)
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: Account(role=Role.ADMIN)

    async with asgi_client(api) as client:
        roster = {entry["name"]: entry for entry in (await client.get("/api/apps")).json()}

    assert roster["peer_list"]["hasAppFile"] is True
    assert roster["field_notes"]["hasAppFile"] is False


def test_a_web_with_an_app_server_leaves_each_app_that_does_not_ship_with_druks_to_the_app_server(
    manifests, declared_services
):
    (manifests / "peer-list.yaml").write_text(PEER_LIST)

    files = loader.load_installed_apps(has_app_server=True)

    names = {app.name for app in iter_apps()}
    assert not names & {"peer_list", "field_notes"}
    assert {"core", "chat", "software_factory"} <= names
    # The files as the check read them, for the watchers that web declares later.
    assert [file.name for file in files.values() if file.kind == "App"] == ["peer_list"]
