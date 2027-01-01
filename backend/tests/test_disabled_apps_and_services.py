import sys
from importlib.metadata import EntryPoint, EntryPoints, entry_points

import pytest
from conftest import bind_ambient_session
from druks import cli
from druks.apps import loader
from druks.apps.exceptions import AppNotFound
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.registry import iter_apps, service_registry
from druks.services import Service
from druks.services.exceptions import ServiceDisabledError
from druks.settings import Settings, configure_settings
from druks.testing import asgi_client, configure_app_for_test
from fastapi import FastAPI
from pydantic import BaseModel


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    path = tmp_path / "druks.toml"
    path.write_text("")
    monkeypatch.setenv("DRUKS_CONFIG", str(path))
    return path


async def test_a_disabled_app_is_not_installed(configuration, druks_db, tmp_path, registered_apps):
    configuration.write_text("[apps.software_factory]\nenabled = false\n")
    settings = Settings(data_dir=tmp_path)
    configure_settings(settings)
    loader.load_installed_apps()
    api = configure_app_for_test(settings=settings)
    async with asgi_client(api) as client:
        names = [app["name"] for app in (await client.get("/api/apps")).json()]
    assert "core" in names
    assert "software_factory" not in names

    # Routes mount at boot, so a fresh API shows what this configuration serves.
    api = FastAPI()
    loader.load(api)
    async with asgi_client(api) as client:
        assert (await client.get("/api/apps/software_factory/pages")).status_code == 404


def test_a_disabled_app_never_loads(configuration, monkeypatch, registered_apps):
    configuration.write_text("[apps.broken]\nenabled = false\n")
    installed = entry_points(group="druks.apps")
    broken = EntryPoint("broken", "broken_app:App", "druks.apps")
    monkeypatch.setattr(loader, "entry_points", lambda group: EntryPoints([*installed, broken]))

    configure_settings(Settings())
    loader.load_installed_apps()
    assert "broken" not in {app.name for app in iter_apps()}


def test_an_app_that_no_package_provides_refuses_to_start(configuration):
    configuration.write_text("[apps.unknown]\nenabled = false\n")
    configure_settings(Settings())

    with pytest.raises(AppNotFound, match="apps.unknown"):
        loader.load_installed_apps()


def test_a_service_registers_before_druks_toml_is_read(
    declared_services, configuration, monkeypatch
):
    monkeypatch.setenv("DRUKS_CONFIG", "/nonexistent/druks.toml")

    class Acme(Service):
        class Settings(BaseModel):
            url: str

    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    assert "acme" in service_registry


async def test_a_disabled_service_is_not_installed(
    declared_services, configuration, druks_db, tmp_path
):
    configuration.write_text("[services.acme]\nenabled = false\n")

    class Acme(Service):
        class Settings(BaseModel):
            url: str

    settings = Settings(data_dir=tmp_path)
    configure_settings(settings)
    bind_ambient_session(druks_db)
    await Service.sync_configuration(druks_db)
    api = configure_app_for_test(settings=settings)
    async with asgi_client(api) as client:
        slugs = [card["slug"] for card in (await client.get("/api/services")).json()]
        response = await client.post("/api/services/acme", json={"url": "https://acme.test"})
    assert "linear" in slugs
    assert "acme" not in slugs
    assert response.status_code == 404
    with pytest.raises(ServiceDisabledError, match="services.acme"):
        await Acme.get()


async def test_a_table_that_holds_only_enabled_leaves_the_card_to_the_services_page(
    declared_services, configuration, druks_db, tmp_path
):
    configuration.write_text("[services.acme]\nenabled = true\n")

    class Acme(Service):
        class Settings(BaseModel):
            url: str

    settings = Settings(data_dir=tmp_path)
    configure_settings(settings)
    bind_ambient_session(druks_db)
    await Service.sync_configuration(druks_db)
    api = configure_app_for_test(settings=settings)
    async with asgi_client(api) as client:
        response = await client.post("/api/services/acme", json={"url": "https://acme.test"})

    assert response.status_code == 200


@pytest.fixture
def unloaded_services(declared_services, monkeypatch):
    for slug in ("stripe", "cloudflare"):
        service_registry._items.pop(slug, None)
        for module in (f"druks.services.{slug}", f"druks.services.{slug}.services"):
            monkeypatch.delitem(sys.modules, module, raising=False)


def test_druks_toml_adds_a_service_of_druks_that_no_app_uses(
    unloaded_services, configuration, registered_apps
):
    configuration.write_text("[services.stripe]\nenabled = true\n")
    configure_settings(Settings())
    loader.load_installed_apps()

    assert "stripe" in service_registry


CHARGES = """{apiVersion: druks/v1, kind: Step, name: list-stripe-charges,
secrets: [stripe.secret_key], run: "true"}"""


def test_a_manifest_file_turns_on_the_service_of_druks_that_it_names(
    unloaded_services, configuration, monkeypatch, registered_apps, tmp_path, capsys
):
    step_file = tmp_path / "list-stripe-charges.yaml"
    step_file.write_text(CHARGES)
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", "--no-lint", str(step_file)])

    cli.main()

    assert capsys.readouterr().out == f"{step_file}: ok\n"
    assert "stripe" in service_registry


def test_a_manifest_file_turns_on_no_service_that_druks_toml_turns_off(
    unloaded_services, configuration, tmp_path
):
    configuration.write_text("[services.stripe]\nenabled = false\n")
    configure_settings(Settings())
    step_file = tmp_path / "list-stripe-charges.yaml"
    step_file.write_text(CHARGES)

    with pytest.raises(ManifestError, match="the service 'stripe', and no such service"):
        check_manifests([step_file], lint=False)


def test_a_record_keeps_the_slug_of_a_service_that_nothing_turns_on(unloaded_services, tmp_path):
    app_file = tmp_path / "shop.yaml"
    app_file.write_text(
        "{apiVersion: druks/v1, kind: App, name: shop, records: [{name: stripe, fields: "
        "[{name: color, type: text, key: true}, {name: beside, type: stripe}]}]}"
    )

    check_manifests([app_file], lint=False)


def test_the_check_names_the_library_that_a_service_of_a_file_needs(
    unloaded_services, monkeypatch, tmp_path
):
    # Python then raises the error of a library that is not installed.
    monkeypatch.setitem(sys.modules, "cloudflare", None)
    step_file = tmp_path / "list-cloudflare-zones.yaml"
    step_file.write_text(
        "{apiVersion: druks/v1, kind: Step, name: list-cloudflare-zones, "
        'secrets: [cloudflare.api_token], run: "true"}'
    )

    with pytest.raises(ManifestError, match=r"Install druks\[cloudflare\]"):
        check_manifests([step_file], lint=False)


@pytest.mark.parametrize(
    "body, key",
    [
        ('[apps.software_factory]\nenabled = false\nicon = "wrench"', "apps.software_factory"),
        ('[apps.software_factory]\nenabled = "no"', "apps.software_factory.enabled"),
        ("[services.jira]\nenabled = 1", "services.jira.enabled"),
        ('[services.jira]\nenabled = false\nurl = "https://jira.test"', "services.jira"),
    ],
)
def test_a_malformed_table_refuses_to_start(configuration, body, key):
    configuration.write_text(body)

    with pytest.raises(ValueError, match=key):
        Settings()
