import sys

import pytest
import yaml
from druks import cli
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.services import Service
from pydantic import BaseModel, SecretStr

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
      - name: account
        type: gmail
      - name: due
        type: time
  - name: Product
    fields:
      - name: name
        type: slug
        key: true
      - name: profile
        type: markdown
instructions:
  - name: compare
    prompt: |
      Compare {{ record.profile }} with {{ record.product.profile }},
      as of {{ workflow.started_at }}.
workflows:
  - name: compare_peer
    record: Peer
    label: Compare again
    runs:
      onRecordAdd: true
      onRecordChange: [Peer, Product]
      onWorkflowFinished: [osv-scan-dependencies, score_peer]
      onDemand: true
    needs: [profile, product.profile]
    inputs:
      - name: brief
        type: text
    outputs:
      - name: url
    steps:
      - name: compare
        instruction: compare
      - name: tabulate
        run: |
          print("{}")
        shell: python
        secrets: [account]
      - name: review
        person: true
        shows: [profile]
      - name: publish
        uses: wrangler-deploy-repo
      - name: headline
        outputs:
          - name: title
            type: text
            value: "{{ record.repo }}"
          - name: summary
            value: "{{ workflow.answers }}"
  - name: score_peer
    record: Peer
    runs:
      onRecordAdd: true
      onSchedule: due
    inputs:
      - name: brief
    steps:
      - name: score
        run: "true"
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


@pytest.fixture(autouse=True)
def services(declared_services):
    # The examples name two services that an app declares in Python.
    class Cloudflare(Service):
        class Settings(BaseModel):
            api_token: SecretStr
            account_id: str

    class Gmail(Service):
        pass


def write_manifest(folder, name, change=None):
    """Write one example file. ``change`` breaks its content first."""
    path = folder / name
    path.write_text(EXAMPLES[name])
    if change:
        manifest = yaml.safe_load(EXAMPLES[name])
        change(manifest)
        path.write_text(yaml.safe_dump(manifest))
    return path


def test_the_check_accepts_the_examples_of_the_plan_as_one_installation(tmp_path):
    check_manifests(write_installation(tmp_path))


def write_installation(folder, name=None, change=None):
    """Write every example file. ``change`` breaks the file ``name`` first."""
    return [write_manifest(folder, each, change if each == name else None) for each in EXAMPLES]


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
            lambda manifest: step(manifest, "headline")["outputs"].append({"name": "subtitle"}),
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


def runs(manifest):
    return manifest["workflows"][0]["runs"]


def use_a_missing_step_file(manifest):
    step(manifest, "publish").update(uses="wrangler-deploy-site")
    # The output 'url' of the workflow has only a name, and the Step file gave its type.
    del manifest["workflows"][0]["outputs"]


def misspell_a_value_of_a_prompt_that_two_steps_use(manifest):
    manifest["instructions"][0].update(prompt="Use {{ workflow.breif }}.")
    manifest["workflows"][0]["steps"].append({"name": "compare_again", "instruction": "compare"})


@pytest.mark.parametrize(
    ("name", "change", "key", "reason"),
    [
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[2].update(type="Prodct"),
            "records.0.fields.2.type",
            "'Prodct' names no type, no record of the app and no service",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][1]["inputs"][0].update(
                fields=[{"name": "owner", "type": "Persn"}]
            ),
            "workflows.1.inputs.0.fields.0.type",
            "'Persn' names no type, no record of the app and no service",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0].update(record="Pear"),
            "workflows.0.record",
            "'Pear' names no record of the app",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(onRecordChange=["Peer", "Feature"]),
            "workflows.0.runs.onRecordChange",
            "'Feature' names no record of the app",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(instruction="compair"),
            "workflows.0.steps.0.instruction",
            "'compair' names no instruction of the file",
        ),
        (
            "peer-tracker.yaml",
            use_a_missing_step_file,
            "workflows.0.steps.3.uses",
            "'wrangler-deploy-site' names no Step file",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(onWorkflowFinished=["osv-scan-images"]),
            "workflows.0.runs.onWorkflowFinished",
            "'osv-scan-images' names no workflow",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest.update(watches="gmial"),
            "watches",
            "'gmial' names no service",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(secrets=["cloudflair.api_token"]),
            "secrets",
            "'cloudflair.api_token' names the service 'cloudflair', and no such service exists",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(secrets=["cloudflare.account_id"]),
            "secrets",
            "'account_id' is not a secret field of the service 'cloudflare'. "
            "Its secret fields are: api_token.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(secrets=["profile"]),
            "workflows.0.steps.1.secrets",
            "'profile' names nothing that is typed with a service",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["needs"].append("summary"),
            "workflows.0.needs",
            "'summary' names a value that no input and no field gives",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "review").update(shows=["url"]),
            "workflows.0.steps.2.shows",
            "'url' names a value that no input, field or earlier output gives",
        ),
        (
            "peer-tracker.yaml",
            misspell_a_value_of_a_prompt_that_two_steps_use,
            "instructions.0.prompt",
            "'workflow.breif' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "headline")["outputs"][0].update(
                value="{{ record.prodct.profile | upper }}"
            ),
            "workflows.0.steps.4.outputs.0.value",
            "'record.prodct.profile' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].update(prompt="Use {{ record.profile."),
            "instructions.0.prompt",
            "Line 1 is not a template: ",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(name="profile"),
            "workflows.0.steps.1.name",
            "The step 'profile' has the name of a value of its workflow",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["outputs"].append({"name": "verdict"}),
            "workflows.0.outputs.1",
            "The output 'verdict' has only a name",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(onSchedule="profile"),
            "workflows.0.runs.onSchedule",
            "'profile' is neither a cron nor a 'time' field of the record",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest["runs"].update(onSchedule="0 */5 * * * *"),
            "runs.onSchedule",
            "'0 */5 * * * *' is not a cron",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][1]["inputs"][0].update(type="number"),
            "workflows.1.inputs.0",
            "The add form of 'Peer' has the input 'brief' twice, with the types 'text' and "
            "'number'",
        ),
        (
            "resend.yaml",
            lambda manifest: manifest.update(name="gmail"),
            "name",
            "Druks has a service with the slug 'gmail'",
        ),
    ],
)
def test_the_check_refuses_a_name_that_nothing_gives(tmp_path, name, change, key, reason):
    paths = write_installation(tmp_path, name, change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value).startswith(f"{tmp_path / name}: {key}: {reason}")
    assert len(str(refused.value).splitlines()) == 1


def test_the_check_refuses_a_name_that_an_installed_file_has_taken(tmp_path):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_installation(installation)
    newcomer = tmp_path / "mail.yaml"
    newcomer.write_text(EXAMPLES["resend.yaml"])

    check_manifests([newcomer])
    with pytest.raises(ManifestError) as refused:
        check_manifests([newcomer], installation=installation)

    assert str(refused.value) == (
        f"{newcomer}: name: The name 'resend' is taken by {installation / 'resend.yaml'}. "
        "An installation has one part of each name. Give this one another name."
    )


def test_a_given_file_replaces_the_installed_file_with_its_file_name(tmp_path):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_installation(
        installation, "wrangler-deploy-repo.yaml", lambda manifest: manifest.update(secrets=["x"])
    )
    (tmp_path / "new").mkdir()

    check_manifests(
        [write_manifest(tmp_path / "new", "wrangler-deploy-repo.yaml")], installation=installation
    )


def test_the_check_refuses_an_installation_folder_that_does_not_exist(tmp_path):
    with pytest.raises(ManifestError) as refused:
        check_manifests(
            [write_manifest(tmp_path, "resend.yaml")], installation=tmp_path / "manifests"
        )

    assert str(refused.value) == f"{tmp_path / 'manifests'}: The folder does not exist."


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

    installation = tmp_path / "manifests"
    installation.mkdir()
    (installation / "mail.yaml").write_text(EXAMPLES["resend.yaml"])
    monkeypatch.setattr(
        sys, "argv", ["druks", "check", "manifest", str(good), "--installation", str(installation)]
    )
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert f"{good}: name: The name 'resend' is taken" in str(exited.value.code)
