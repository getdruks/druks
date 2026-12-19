from importlib import import_module

import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry

APP_FILE = """
apiVersion: druks/v1
kind: App
name: follow_ups
records:
  - name: Account
    fields: [{{name: account, type: {slug}, key: true}}]
workflows:
  - name: read_account
    record: Account
    runs: {{onDemand: true}}
    steps: [{{name: read, run: "true", access: [{access}]}}]
"""


@pytest.mark.parametrize(
    ("slug", "name", "access"),
    [
        ("google_analytics", "GoogleAnalytics", "google_analytics.read"),
        ("google_calendar", "GoogleCalendar", "google_calendar.events, google_calendar.read"),
        ("google_sheets", "GoogleSheets", "google_sheets.read, google_sheets.write"),
        ("google_docs", "GoogleDocs", "google_docs.read, google_docs.write"),
        ("google_drive", "GoogleDrive", "google_drive.read, google_drive.files"),
        ("google_search_console", "GoogleSearchConsole", "google_search_console.read"),
        ("google_slides", "GoogleSlides", "google_slides.read, google_slides.write"),
        ("outlook_mail", "OutlookMail", "outlook_mail.read, outlook_mail.write, outlook_mail.send"),
        ("outlook_calendar", "OutlookCalendar", "outlook_calendar.read, outlook_calendar.write"),
        ("microsoft_excel", "MicrosoftExcel", "microsoft_excel.write, microsoft_excel.write_all"),
        ("microsoft_teams", "MicrosoftTeams", "microsoft_teams.read, microsoft_teams.send"),
        ("sharepoint", "Sharepoint", "sharepoint.read, sharepoint.write"),
        ("onedrive", "Onedrive", "onedrive.read, onedrive.write"),
        # Zoom takes no scope at a refresh, so it gives no names.
        ("zoom", "Zoom", "zoom"),
    ],
)
def test_a_step_of_an_app_file_gives_the_sign_in_of_the_service_to_its_box(
    declared_services, tmp_path, slug, name, access
):
    # No app of the suite uses the service, so only this test declares it.
    service_registry.register(getattr(import_module(f"druks.services.{slug}"), name))
    app_file = tmp_path / "follow-ups.yaml"
    app_file.write_text(APP_FILE.format(slug=slug, access=access))

    check_manifests([app_file])
