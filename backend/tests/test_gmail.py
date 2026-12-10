import sys

from druks.apps import loader
from druks.manifests.check import check_manifests

MAILBOX = """
apiVersion: druks/v1
kind: App
name: mailbox
records:
  - name: Mailbox
    fields: [{name: account, type: gmail, key: true}]
workflows:
  - name: list_drafts
    record: Mailbox
    runs: {onDemand: true}
    steps:
      - name: list
        run: "true"
        access: [gmail.read]
"""


def test_a_step_of_an_app_file_gives_a_gmail_sign_in_to_its_box(
    declared_services, monkeypatch, tmp_path
):
    # No app of the suite uses Gmail, so the test adds it as druks.toml does.
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    app_file = tmp_path / "mailbox.yaml"
    app_file.write_text(MAILBOX)

    check_manifests([app_file])
