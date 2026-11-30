import sys

import pytest
import yaml
from druks import cli
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError

EXAMPLES = {
    "peer-tracker.yaml": """
apiVersion: druks/v1
kind: App
name: peer_tracker
records:
  - name: Peer
    fields:
      - name: repo
        type: repository
        key: true
      - name: profile
        type: markdown
      - name: product
        type: Product
instructions:
  - name: compare
    prompt: Compare {{ record.profile }} with {{ record.product.profile }}.
workflows:
  - name: compare_peer
    record: Peer
    label: Compare again
    runs:
      onRecordAdd: true
      onRecordChange: [Peer, Product]
      onDemand: true
    needs: [profile, product.profile]
    steps:
      - name: compare
        instruction: compare
      - name: tabulate
        run: |
          print("{}")
        shell: python
      - name: review
        person: true
        shows: [profile]
      - name: publish
        uses: wrangler-deploy-repo
      - name: title
        outputs:
          - name: title
            type: text
            value: "{{ record.repo }}"
""",
    "wrangler-deploy-repo.yaml": """
apiVersion: druks/v1
kind: Step
name: wrangler-deploy-repo
inputs:
  - name: repo
    type: repository
outputs:
  - name: url
    type: text
secrets: [cloudflare.api_token]
run: |
  npx --yes wrangler@4 deploy
""",
    "resend.yaml": """
apiVersion: druks/v1
kind: Service
name: resend
host: api.resend.com
secrets:
  - name: api_key
    label: API key
""",
    "gmail-watch-inbox.yaml": """
apiVersion: druks/v1
kind: Watcher
name: gmail-watch-inbox
watches: gmail
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: gmail.email_received
  fields: [sender, subject, snippet]
run: |
  echo '[]'
""",
    "osv-scan-dependencies.yaml": """
apiVersion: druks/v1
kind: Workflow
name: osv-scan-dependencies
runs:
  onDemand: true
steps:
  - name: scan
    run: osv-scanner .
""",
}


def write_manifest(folder, name, change=None):
    """Write one example file. ``change`` breaks its content first."""
    path = folder / name
    path.write_text(EXAMPLES[name])
    if change:
        manifest = yaml.safe_load(EXAMPLES[name])
        change(manifest)
        path.write_text(yaml.safe_dump(manifest))
    return path


def test_the_check_accepts_each_example_of_the_plan(tmp_path):
    check_manifests([write_manifest(tmp_path, name) for name in EXAMPLES])


def step(manifest, name):
    return next(step for step in manifest["workflows"][0]["steps"] if step["name"] == name)


def fields(manifest):
    return manifest["records"][0]["fields"]


@pytest.mark.parametrize(
    ("name", "change", "key", "reason"),
    [
        (
            "resend.yaml",
            lambda manifest: manifest.update(apiVersion="druks/v2"),
            "apiVersion",
            "druks/v1",
        ),
        (
            "resend.yaml",
            lambda manifest: manifest.update(kind="Skill"),
            "",
            "'kind'",
        ),
        (
            "resend.yaml",
            lambda manifest: manifest.update(api_version=manifest.pop("apiVersion")),
            "api_version",
            "Extra inputs",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[1].update(type="big number"),
            "records.0.fields.1.type",
            "'big number' is not a type",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[1].update(name="status"),
            "records.0.fields.1.name",
            "'status'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[2].update(type="repository"),
            "records.0",
            "repo and product",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[1].update(optional=True),
            "records.0.fields.1.optional",
            "Extra inputs",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[0].update(key="yes"),
            "records.0.fields.0.key",
            "valid boolean",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(run="true"),
            "workflows.0.steps.0",
            "'run' and 'instruction'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "title")["outputs"].append({"name": "subtitle"}),
            "workflows.0.steps.4",
            "give each output of the step a 'value'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(shell="python"),
            "workflows.0.steps.0",
            "'shell' and no 'run'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(shows=["profile"]),
            "workflows.0.steps.0",
            "'shows' and no 'person'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["runs"].pop("onDemand"),
            "workflows.0",
            "'label' and no 'onDemand'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0].pop("record"),
            "workflows.0",
            "'onRecordAdd' and has no 'record'",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["runs"].update(onRecordAdd=True),
            "",
            "a Workflow file has no record",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(prompt="Deploy the repository."),
            "",
            "one of 'run' and 'prompt'",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(prompt=manifest.pop("run"), shell="bash"),
            "",
            "'shell' and no 'run'",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(name="wrangler-deploy"),
            "name",
            "'wrangler-deploy' is not a pool name",
        ),
        (
            "resend.yaml",
            lambda manifest: manifest.update(name="Resend Mail"),
            "name",
            "'Resend Mail' is not a slug",
        ),
    ],
)
def test_the_check_refuses_a_broken_copy_with_its_file_and_key(tmp_path, name, change, key, reason):
    path = write_manifest(tmp_path, name, change)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    (refusal,) = [line for line in str(refused.value).splitlines() if reason in line]
    assert refusal.startswith(f"{path}: {key}")


def test_the_check_refuses_a_key_that_a_file_has_twice(tmp_path):
    path = tmp_path / "resend.yaml"
    path.write_text(EXAMPLES["resend.yaml"] + "host: api.example.com\n")

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value).startswith(f"{path}: The key 'host' is here twice.")
    assert "line 9" in str(refused.value)


def test_the_check_reports_every_refusal_of_every_file(tmp_path):
    def break_twice(manifest):
        manifest.update(name="Resend Mail")
        del manifest["host"]

    service = write_manifest(tmp_path, "resend.yaml", break_twice)
    step_file = write_manifest(
        tmp_path, "wrangler-deploy-repo.yaml", lambda manifest: manifest.update(name="deploy")
    )
    not_yaml = tmp_path / "broken.yaml"
    not_yaml.write_text("name: [unclosed")

    with pytest.raises(ManifestError) as refused:
        check_manifests([service, tmp_path / "missing.yaml", not_yaml, step_file])

    assert [line.split(": ")[0] for line in str(refused.value).splitlines()] == [
        str(service),
        str(service),
        str(tmp_path / "missing.yaml"),
        str(not_yaml),
        str(step_file),
    ]


def test_the_command_prints_ok_for_each_file_and_exits_non_zero_on_a_refusal(
    tmp_path, monkeypatch, capsys
):
    good = write_manifest(tmp_path, "resend.yaml")
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(good)])
    cli.main()
    assert capsys.readouterr().out == f"{good}: ok\n"

    bad = write_manifest(tmp_path, "gmail-watch-inbox.yaml", lambda manifest: manifest.pop("run"))
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(bad)])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert f"{bad}: run: Field required" in str(exited.value.code)
