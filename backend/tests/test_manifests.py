import importlib
import os
import shutil
import sys
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import druks.settings
import pytest
import yaml
from cloudflare import AsyncCloudflare
from druks import cli
from druks.durable import FatalError
from druks.files import File
from druks.manifests import constants, spec
from druks.manifests.check import Installation, check_manifests
from druks.manifests.datastructures import NoBox
from druks.manifests.exceptions import ManifestError
from druks.manifests.files import AgentFile, ManifestSet
from druks.manifests.loader import list_scopes
from druks.prompts.resolver import TemplateTime, get_template_from_text
from druks.registry import service_registry
from druks.services import Service, auth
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
      - name: notes
        type: text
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
      onWorkflowFinished: [score_peer]
      onDemand: true
    needs: [profile, product.profile]
    inputs:
      - name: brief
        type: text
        optional: true
    outputs:
      - name: url
    steps:
      - name: compare
        instruction: compare
      - name: tabulate
        run: |
          print("{}")
        shell: python
      - name: review
        ask: [profile]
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
        type: text
        optional: true
    steps:
      - name: score
        run: "true"
  - name: publish_site
    record: Peer
    runs:
      onEvent:
        github.repo_pushed:
          when: "{{ event.to_default_branch }}"
    steps:
      - name: publish
        uses: wrangler-deploy-repo
""",
    "mailbox.yaml": """
apiVersion: druks/v1
kind: App
name: mailbox
records:
  - name: Mailbox
    fields:
      - name: account
        type: gmail
        key: true
workflows:
  - name: sort_mail
    record: Mailbox
    runs:
      onDemand: true
    steps:
      - name: sort
        run: "true"
        access: [gmail.read]
""",
    "lead-desk.yaml": """
apiVersion: druks/v1
kind: App
name: lead_desk
instructions:
  - name: draft_reply
    prompt: Draft a reply to {{ record.company }} for {{ record.owner }}.
    outputs:
      - {name: reply, type: markdown}
records:
  - name: Lead
    fields:
      - {name: company, type: text, key: true}
      - {name: owner, type: user, editable: true}
      - {name: reply, type: markdown}
workflows:
  - name: answer_lead
    record: Lead
    runs:
      onRecordAdd: true
    inputs:
      - {name: owner, optional: true}
    steps:
      - {name: draft, instruction: draft_reply}
      - {name: review, ask: [reply]}
      - {name: send, run: "true", actor: owner, access: [gmail.compose]}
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
    "mailgun.yaml": """
apiVersion: druks/v1
kind: Service
name: mailgun
host: api.mailgun.net
secrets:
  - name: api_key
    label: API key
""",
    "acme-orders.yaml": """
apiVersion: druks/v1
kind: Service
name: acme_orders
host: orders.acme.example
secrets:
  - name: api_key
    label: API key
    header: X-Api-Key
""",
    "gmail-watch-inbox.yaml": """
apiVersion: druks/v1
kind: Watcher
name: gmail-watch-inbox
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: gmail.email_received
  fields: [sender, subject, snippet]
run: |
  async def poll(gmail, position):
      return position, []
""",
    "cloudflare-watch-deploys.yaml": """
apiVersion: druks/v1
kind: Watcher
name: cloudflare-watch-deploys
watches: cloudflare
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: cloudflare.deployed
  fields: [sender, subject]
run: from acme_deploys.watchers import poll
""",
    "acme-list-new-items.yaml": """
apiVersion: druks/v1
kind: Watcher
name: acme-list-new-items
watches: acme
access: [acme.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme.item_added
  fields: [title]
call: acme.list_new_items
with:
  folder: Billing
""",
    "ledger-list-new-items.yaml": """
apiVersion: druks/v1
kind: Watcher
name: ledger-list-new-items
watches: ledger
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: ledger.item_added
  fields: [title]
call: ledger.list_new_items
with:
  folder: Billing
""",
    "acme-new-orders.yaml": """
apiVersion: druks/v1
kind: Watcher
name: acme-new-orders
watches: acme_orders
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme_orders.order_created
  label: A new order arrives
  fields: [order_id, customer, url]
run: |
  async def poll(orders, position):
      # With no "after", this API gives the cursor of now and no orders.
      page = await orders.request("GET", "/orders", params={"after": position} if position else {})
      return page["cursor"], page["orders"]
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


class ItemsClient:
    """A watcher lists new items. A step reads or deletes one item.
    A step can also upload a file."""

    calls = ("list_new_items", "get_item", "delete_item", "upload")

    async def list_new_items(self, position, folder, limit=20):
        return position, []

    async def get_item(self, item_id, query=None):
        return {}

    async def delete_item(self, item_id) -> None:
        pass

    async def upload(self, file: File) -> dict:
        return {}


@pytest.fixture(autouse=True)
def services(declared_services):
    # The examples name services that an app declares in Python. Druks has a
    # cloudflare service of its own, which the one of the examples replaces here.
    service_registry._items.pop("cloudflare", None)

    class Cloudflare(Service):
        host = "api.cloudflare.com"

        class Settings(BaseModel):
            api_token: SecretStr
            account_id: str

        @classmethod
        async def get_client(cls) -> ItemsClient:
            return ItemsClient()

    class Notary(Service):
        """A service that people do not sign in to, and that has no host."""

        class Settings(BaseModel):
            api_key: SecretStr

    class Gmail(Service):
        host = "gmail.googleapis.com"

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
                token_endpoint="https://oauth2.googleapis.com/token",
                identity_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
                identity_key="email",
                access={
                    "read": ("https://www.googleapis.com/auth/gmail.readonly",),
                    "compose": ("https://www.googleapis.com/auth/gmail.compose",),
                    "modify": ("https://www.googleapis.com/auth/gmail.modify",),
                },
            )

        @classmethod
        async def get_client(cls, connection) -> ItemsClient:
            return ItemsClient()

    class Acme(Service):
        """A service that people sign in to, whose client a watcher calls."""

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://login.acme.example/authorize",
                token_endpoint="https://login.acme.example/token",
                identity_endpoint="https://login.acme.example/me",
                identity_key="email",
                access={"read": ("items.read",)},
            )

        @classmethod
        async def get_client(cls, connection) -> ItemsClient:
            return ItemsClient()

    class Ledger(Service):
        """A service that people do not sign in to and that has no host, whose client a
        watcher calls."""

        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

        @classmethod
        async def get_client(cls) -> ItemsClient:
            return ItemsClient()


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


# A fake App file that has each shape of the format.
VENDOR_REVIEW = Path(__file__).parent / "vendor-review.yaml"


def test_the_check_accepts_an_app_file_with_each_shape_of_the_format():
    check_manifests([VENDOR_REVIEW, VENDOR_REVIEW.with_name("mailgun.yaml")])


def name_in_writes(*names):
    return lambda manifest: manifest["instructions"][2]["outputs"][0].update(writes=list(names))


def approve_a_plan(manifest):
    manifest["records"][0]["fields"].append(
        {"name": "approval", "type": "approval", "of": ["summary"]}
    )
    name_in_writes("approval")(manifest)


def count_the_plans(manifest):
    manifest["records"][0]["fields"].append({"name": "plans", "type": "number", "count": "Plan"})
    name_in_writes("plans")(manifest)


@pytest.mark.parametrize(
    ("change", "key", "reason"),
    [
        (
            name_in_writes("price"),
            "instructions.2.outputs.0.writes",
            "'writes' names 'price', and the record 'Plan' has no field with that name. Name "
            "a field of 'Plan'.",
        ),
        (
            name_in_writes("code"),
            "instructions.2.outputs.0.writes",
            "'writes' names 'code', the key of 'Plan'. The agent gives the key of each row. "
            "Remove 'code' from 'writes'.",
        ),
        (
            approve_a_plan,
            "instructions.2.outputs.0.writes",
            "'writes' names 'approval', an approval. A step cannot write an approval. Remove "
            "'approval' from 'writes'.",
        ),
        (
            lambda manifest: (
                fields(manifest).append({"name": "buyer", "type": "guest"}),
                manifest["workflows"].append(
                    {
                        "name": "note_plan",
                        "record": "Plan",
                        "steps": [{"name": "note", "run": "true"}],
                    }
                ),
                name_in_writes("buyer")(manifest),
            ),
            "instructions.2.outputs.0.writes",
            "A step cannot write the guest field 'buyer'. Remove it from the output.",
        ),
        (
            count_the_plans,
            "instructions.2.outputs.0.writes",
            "Druks counts 'plans' only on a page. Name a field that a table holds.",
        ),
        (
            lambda manifest: manifest["instructions"][0]["outputs"][0].update(writes=["tier"]),
            "instructions.0.outputs.0.writes",
            "The output 'questions' has 'writes', and it is no 'many' output of a record "
            "with a key. Druks finds each row that the agent writes by its key. Remove "
            "'writes'.",
        ),
        (
            lambda manifest: manifest["instructions"][2]["outputs"][0].update(
                writes=["tier"], value=[{"code": "team"}]
            ),
            "instructions.2.outputs.0.writes",
            "The output 'plans' has 'writes' and 'value'. 'writes' names the fields that the "
            "agent gives, and Druks fills a 'value' with no agent. Remove 'writes'.",
        ),
        (
            lambda manifest: manifest["workflows"][2]["steps"][0]["outputs"][0].update(
                writes=["tier"]
            ),
            "workflows.2.steps.0.outputs",
            "The output 'plans' has 'writes'. Only an output of an instruction of an App file "
            "takes 'writes'. Remove 'writes'.",
        ),
    ],
)
def test_the_check_refuses_writes_that_an_agent_cannot_write(tmp_path, change, key, reason):
    manifest = yaml.safe_load(VENDOR_REVIEW.read_text())
    change(manifest)
    path = tmp_path / "vendor-review.yaml"
    path.write_text(yaml.safe_dump(manifest))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path, VENDOR_REVIEW.with_name("mailgun.yaml")])

    assert str(refused.value) == f"{path}: {key}: {reason}"


TWO_DOCUMENTS = [{"name": "plan", "type": "markdown"}, {"name": "report", "type": "markdown"}]


def answer_two_documents(manifest):
    """The Step file has a prompt in place of its script."""
    del manifest["run"], manifest["secrets"]
    manifest.update(prompt="Plan the next release.", outputs=TWO_DOCUMENTS)


@pytest.mark.skipif(
    not os.environ.get("DRUKS_TEST_APP_FILE"),
    reason="DRUKS_TEST_APP_FILE names no App file to check",
)
def test_the_check_accepts_the_app_file_that_druks_test_app_file_names():
    check_manifests([Path(os.environ["DRUKS_TEST_APP_FILE"])])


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
            "mailgun.yaml",
            lambda manifest: manifest.update(apiVersion="druks/v2"),
            "apiVersion",
            "druks/v1",
        ),
        (
            "mailgun.yaml",
            lambda manifest: manifest.update(kind="Skill"),
            "kind",
            "Write App, Workflow, Step, Service or Watcher.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[1].update(type="big number"),
            "records.0.fields.1.type",
            "'big number' is not a type",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[1].update(name="key"),
            "records.0.fields.1.name",
            "A field cannot take the name 'key'. Druks keeps the names id, key, status, "
            "created_at and updated_at for its own values of a record.",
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
            "The format has no key 'optional' here. Remove the key, or correct its name.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[3].update(name="since"),
            "records.0.fields.3.name",
            "A field cannot take the name 'since'. Druks gives each run the value "
            "workflow.since, so no input and no output can fill the field.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(name="tabulate.write"),
            "workflows.0.steps.1.name",
            "'tabulate.write' is not a slug",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[3].update(type="number", choices=["low"]),
            "records.0.fields.3",
            "'notes' has 'choices' and the type 'number'. Each choice is a text",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[3].update(maxLength=2**31),
            "records.0.fields.3.maxLength",
            "The limit 2147483648 is above 2147483647, the largest limit that Druks takes.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["inputs"].append(
                {"name": "depth", "type": "number", "minimum": float("nan")}
            ),
            "workflows.0.inputs.1.minimum",
            "The limit nan is no number that a value can reach.",
        ),
        (
            "mailgun.yaml",
            lambda manifest: manifest.update(host="https://api.mailgun.net"),
            "host",
            "'https://api.mailgun.net' is not a host",
        ),
        (
            "acme-orders.yaml",
            lambda manifest: manifest["secrets"].append({"name": "token", "header": "x-api-key"}),
            "secrets",
            "Two secrets name the header 'X-Api-Key'. A header carries one secret, and the case "
            "of its letters does not count. Give one of the two another header.",
        ),
        (
            "acme-orders.yaml",
            lambda manifest: manifest.update(facts=[{"name": "account", "header": "X-Account"}]),
            "facts.0.header",
            "The format has no key 'header' here. Remove the key, or correct its name.",
        ),
        (
            "acme-orders.yaml",
            lambda manifest: manifest["secrets"][0].update(header="X-Api-Key:"),
            "secrets.0.header",
            "'X-Api-Key:' is not the name of an HTTP header. Give a name with no space and no "
            "colon, such as X-Api-Key.",
        ),
        (
            "acme-orders.yaml",
            lambda manifest: manifest["secrets"][0].update(header=""),
            "secrets.0.header",
            "'' is not the name of an HTTP header.",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest["emits"].update(fields=["model_dump"]),
            "emits.fields",
            "A pydantic model cannot take 'model_dump' as a field.",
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
            lambda manifest: fields(manifest)[1].pop("type"),
            "records.0.fields.1",
            "The field 'profile' has no type",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0].pop("record"),
            "workflows.0",
            "'onRecordAdd' and has no 'record'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                manifest["workflows"][0].pop("record"),
                manifest["workflows"][0]["runs"].pop("onRecordAdd"),
            ),
            "workflows.0",
            "The workflow runs 'onRecordChange' and has no 'record'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "review").update(
                outputs=[{"name": "verdict", "type": "text"}]
            ),
            "workflows.0.steps.2",
            "The step has 'ask' and 'outputs'",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "draft").update(message="Send it?"),
            "workflows.0.steps.0",
            "Move 'message' to an 'ask' step.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "review").update(message="{{ record.missing }}"),
            "workflows.0.steps.1.message",
            "missing",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "draft").update(approves="approval"),
            "workflows.0.steps.0",
            "The step has 'approves' and no 'ask'",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "send").update(requestChanges="draft"),
            "workflows.0.steps.2",
            "Move 'requestChanges' to an 'ask' step.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(inputs=[{"name": "review", "type": "approval"}]),
            "inputs.0.type",
            "Only a field of a record can have the type 'approval'",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest["outputs"][0].update(type="approval"),
            "outputs.0.type",
            "Only a field of a record can have the type 'approval'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "publish").update(
                outputs=[{"name": "verdict", "type": "text", "value": "done"}]
            ),
            "workflows.0.steps.3",
            "The step has 'uses' and 'outputs'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].pop("prompt"),
            "instructions.0",
            "The instruction has neither 'prompt' nor 'skills'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0].update(agent="Release manager"),
            "workflows.0.agent",
            "'Release manager' is not the slug of an agent",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["runs"].update(onRecordAdd=True),
            "runs",
            "a Workflow file has no record",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["runs"].update(onRecordChange=["Peer"]),
            "runs",
            "The workflow runs 'onRecordChange', and a Workflow file has no record",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(prompt="Deploy the repository."),
            "",
            "one of 'run' and 'prompt'",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(name="wrangler"),
            "name",
            "'wrangler' is not a pool name",
        ),
        (
            "mailgun.yaml",
            lambda manifest: manifest["secrets"][0].update(name="model_dump"),
            "secrets.0.name",
            "A pydantic model cannot take 'model_dump' as a field",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "publish").update(secrets=["cloudflare.api_token"]),
            "workflows.0.steps.3",
            "The step has 'secrets' and no box of its own",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "publish").update(access=["gmail.read"]),
            "workflows.0.steps.3",
            "The step has 'access' and no box or call of its own",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest.update(watches="cloudflare", access=["cloudflare.read"]),
            "access",
            "People do not sign in to 'cloudflare', and only a sign-in has 'access'",
        ),
        (
            "mailgun.yaml",
            lambda manifest: manifest.update(facts=[{"name": "api_key"}]),
            "",
            "The name 'api_key' is here twice",
        ),
        (
            "mailgun.yaml",
            lambda manifest: manifest.update(secrets=[]),
            "secrets",
            "A Service file has no secret",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(needs=["product.profile.title"]),
            "workflows.0.steps.0.needs",
            "'product.profile.title' reads through more than one link",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["outputs"][0].update(
                value="{{ record.repo }}"
            ),
            "workflows.0.outputs.0.value",
            "The output 'url' of the workflow has a 'value'. Only an output of a step takes one",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["inputs"].append(
                {"name": "home", "type": "repository"}
            ),
            "workflows.0.inputs",
            "The workflow 'compare_peer' has the field 'repo' and the input 'home', each of the "
            "type 'repository'. A workflow works in one repository.",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest.update(call="gmail.list_new_mail"),
            "",
            "A Watcher file has one of 'run' and 'call'. Keep exactly one of them.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.pop("call"),
            "",
            "A Watcher file has one of 'run' and 'call'. Keep exactly one of them.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.update(call="acme"),
            "call",
            "'acme' is not a call. Write the slug of the service, a dot and the name of a call "
            "of its client.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.update(call="ledger.list_new_items"),
            "",
            "'call' names a call of 'ledger', and the file watches 'acme'. Druks calls the "
            "client of the watched service. Name a call of 'acme'.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.update({"with": ["Billing"]}),
            "with",
            "Input should be a valid dictionary",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["steps"][0].update(call="ledger.get_item"),
            "steps.0",
            "The step has 'run' and 'call'. A step has one of 'run', 'instruction', 'ask', "
            "'uses', 'call', 'fail' and 'remove'. Keep one of them.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(fail="Stop."),
            "workflows.0.steps.0",
            "The step has 'instruction' and 'fail'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "headline").update(fail="Stop."),
            "workflows.0.steps.4",
            "The step has 'fail' and 'outputs'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(once=True),
            "workflows.0.steps.1",
            "Only a step with 'call' takes 'once'. Remove 'once'.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                steps=[
                    {
                        "name": "scan",
                        "call": "ledger.get_item",
                        "once": True,
                        "repeat": {"until": "{{ true }}", "every": 1, "times": 2},
                    }
                ]
            ),
            "steps.0",
            "The step has 'once: true' and 'repeat'. Remove one of them.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(
                repeat={"until": "{{ true }}", "every": 1, "times": 2}
            ),
            "workflows.0.steps.0",
            "Only a step with 'call' or 'run' takes 'repeat'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(repeat=None),
            "workflows.0.steps.1",
            "The step has an empty 'repeat'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(repeat={"every": 1, "times": 2}),
            "workflows.0.steps.1.repeat.until",
            "Field required",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(
                repeat={"until": "{{ true }}", "every": 0, "times": 2}
            ),
            "workflows.0.steps.1.repeat.every",
            "greater than or equal to 1",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(
                repeat={"until": "{{ true }}", "every": 1, "times": 1}
            ),
            "workflows.0.steps.1.repeat.times",
            "greater than or equal to 2",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["steps"][0].update({"with": {"item_id": "x"}}),
            "steps.0",
            "The step has 'with' and no 'call'. 'with' gives the arguments of a call. Add "
            "'call', or remove 'with'.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(steps=[{"name": "scan", "call": "ledger"}]),
            "steps.0.call",
            "'ledger' is not a call. Write the slug of the service, a dot and the name of a "
            "call of its client.",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(browser={"headless": True}),
            "",
            "The step has 'browser' and 'run'",
        ),
        (
            "wrangler-deploy-repo.yaml",
            answer_two_documents,
            "outputs",
            "The instruction 'wrangler-deploy-repo' has 2 'markdown' outputs: 'plan' and 'report'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: manifest["instructions"].append(
                {"name": "sum_up", "prompt": "Sum up.", "outputs": TWO_DOCUMENTS}
            ),
            "instructions.1.outputs",
            "The instruction 'sum_up' has 2 'markdown' outputs: 'plan' and 'report'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: manifest["instructions"].append(
                {
                    "name": "sum_up",
                    "prompt": "Sum up.",
                    "outputs": [{"name": "summary", "type": "text", "writes": ["company"]}],
                }
            ),
            "instructions.1.outputs.0.writes",
            "The output 'summary' has 'writes', and it is no 'many' output of a record",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["runs"].update(overlap="yes"),
            "runs.overlap",
            "Input should be a valid boolean",
        ),
    ],
)
def test_the_check_refuses_a_broken_copy_with_its_file_and_key(tmp_path, name, change, key, reason):
    path = write_manifest(tmp_path, name, change)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    (refusal,) = [line for line in str(refused.value).splitlines() if reason in line]
    assert refusal.startswith(f"{path}: {key}")


def in_app_file(manifest):
    return manifest["workflows"][0]


def in_workflow_file(manifest):
    return manifest


SANDBOX_FILES = [
    ("peer-tracker.yaml", in_app_file, "workflows.0.sandbox"),
    ("osv-scan-dependencies.yaml", in_workflow_file, "sandbox"),
]


@pytest.mark.parametrize(("name", "get_workflow"), [file[:2] for file in SANDBOX_FILES])
def test_a_workflow_of_each_kind_of_file_takes_a_shared_sandbox(tmp_path, name, get_workflow):
    def share(manifest):
        get_workflow(manifest)["sandbox"] = "shared"

    check_manifests(write_installation(tmp_path, name, share))


@pytest.mark.parametrize(("name", "get_workflow", "key"), SANDBOX_FILES)
@pytest.mark.parametrize("value", ["isolated", "Shared", True, None, ["shared"]])
def test_the_check_refuses_each_sandbox_that_is_not_shared(
    tmp_path, name, get_workflow, key, value
):
    def change(manifest):
        get_workflow(manifest)["sandbox"] = value

    with pytest.raises(ManifestError) as refused:
        check_manifests(write_installation(tmp_path, name, change))

    assert str(refused.value).splitlines() == [
        f"{tmp_path / name}: {key}: 'sandbox' takes only the value 'shared'. Write "
        "'sandbox: shared', or remove 'sandbox'."
    ]


def test_a_workflow_with_no_sandbox_key_keeps_its_fingerprint():
    manifest = yaml.safe_load(EXAMPLES["osv-scan-dependencies.yaml"])
    plain = spec.Workflow.model_validate(manifest)
    shared = spec.Workflow.model_validate({**manifest, "sandbox": "shared"})

    # The fingerprint is a digest of the keys that the file gives.
    assert "sandbox" not in plain.model_dump_json(exclude_defaults=True)
    assert plain.get_fingerprint({}) != shared.get_fingerprint({})


def test_the_check_counts_an_input_named_like_the_field_once_and_lets_a_step_file_take_two(
    tmp_path,
):
    paths = write_installation(
        tmp_path,
        "peer-tracker.yaml",
        lambda manifest: manifest["workflows"][0]["inputs"].append(
            {"name": "repo", "type": "repository"}
        ),
    )
    write_manifest(
        tmp_path,
        "wrangler-deploy-repo.yaml",
        lambda manifest: manifest["inputs"].append(
            {"name": "mirror", "type": "repository", "optional": True}
        ),
    )

    check_manifests(paths)


def runs(manifest):
    return manifest["workflows"][0]["runs"]


OPTIONAL_WANTED = {"name": "wanted", "type": "text", "optional": True}


def schedule(manifest, record=None, **parts):
    """Give the app the workflow ``check_daily``, which runs on a cron, on ``record`` or
    on no record."""
    workflow = {
        "name": "check_daily",
        "runs": {"onSchedule": "0 9 * * *"},
        "steps": [{"name": "check", "run": "true"}],
        **parts,
    }
    if record:
        workflow["record"] = record
    manifest["workflows"].append(workflow)


def listen_to(manifest, on_event):
    manifest["workflows"][2]["runs"]["onEvent"] = on_event


def push_with_branch(manifest, **parts):
    """``publish_site`` runs on each push, and it has the input ``branch``, which no push
    gives."""
    manifest["workflows"][2]["inputs"] = [{"name": "branch", "type": "text", **parts}]


def use_a_missing_step_file(manifest):
    step(manifest, "publish").update(uses="wrangler-deploy-site")
    # The output 'url' of the workflow has only a name, and the Step file gave its type.
    del manifest["workflows"][0]["outputs"]


def answer_and_count(manifest, counted):
    """The instruction answers ``notes``, and Druks fills ``size`` from ``counted``."""
    manifest["instructions"][0]["outputs"] = [
        {"name": "notes", "type": "text"},
        {"name": "size", "type": "number", "value": f"{{{{ workflow.{counted} | length }}}}"},
    ]


def misspell_a_value_of_a_prompt_that_two_steps_use(manifest):
    manifest["instructions"][0].update(prompt="Use {{ workflow.breif }}.")
    manifest["workflows"][0]["steps"].append({"name": "compare_again", "instruction": "compare"})


def call(manifest, name, **arguments):
    """The Workflow file calls ``name`` in its one step, with ``arguments`` in ``with``."""
    manifest["steps"] = [{"name": "scan", "call": name, "with": arguments}]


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
                fields=[{"name": "owner"}]
            ),
            "workflows.1.inputs.0.fields.0",
            "The field 'owner' has no type",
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
            lambda manifest: runs(manifest).update(onRecordChange=["Product.notes"]),
            "workflows.0.runs.onRecordChange",
            "The record 'Product' has no field 'notes'. Name a field of 'Product'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(onRecordChange=["Peer.profile", "Peer"]),
            "workflows.0.runs.onRecordChange",
            "'Peer' includes each field of 'Peer'. Remove 'Peer' or 'Peer.profile'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                runs(manifest).update(onRecordChange=["Peer"]),
                manifest["workflows"].append(
                    {
                        "name": "watch_product",
                        "record": "Product",
                        "runs": {"onRecordChange": ["Peer"]},
                        "steps": [{"name": "work", "run": "true"}],
                    }
                ),
            ),
            "workflows.3.runs.onRecordChange",
            "The workflow 'watch_product' works on 'Product', and 'Product' does not link to "
            "'Peer', so no change of a 'Peer' reaches a row. Give 'Product' a field typed with "
            "'Peer', or remove 'Peer' from 'onRecordChange'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["inputs"].append(
                {"name": "wanted", "type": "text"}
            ),
            "workflows.0.inputs.1",
            "The workflow 'compare_peer' runs 'onRecordChange' and requires the input 'wanted', "
            "which is no field of 'Peer'. A change gives no inputs, so no change can start the "
            "workflow. Make the input optional, or remove 'onRecordChange'.",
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
            "'gmial' names no service. Name a service of Druks or a Service file.",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest["inputs"].append({"name": "site", "optional": True}),
            "inputs.1",
            "'site' has only a name. Each workflow that uses a Step file has its own record",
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
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(secrets=["github.private_key"]),
            "secrets",
            "Druks gives no secret of the service 'github' to a box",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(secrets=["profile"]),
            "workflows.0.steps.1.secrets",
            "'profile' has no dot. A secret is a secret field of a service, such as "
            "cloudflare.api_token. To give the box a sign-in, name its service in 'access', "
            "such as gmail.read.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: step(manifest, "sort").update(access=["gmial.read"]),
            "workflows.0.steps.0.access",
            "'gmial.read' names the service 'gmial', and no such service exists. Name a "
            "service that people sign in to.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: step(manifest, "sort").update(access=["cloudflare"]),
            "workflows.0.steps.0.access",
            "People do not sign in to 'cloudflare'. 'access' names a service that people sign "
            "in to. Name a secret field of 'cloudflare' in 'secrets'.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: step(manifest, "sort").update(access=["gmail.raed"]),
            "workflows.0.steps.0.access",
            "The service 'gmail' has no access named 'raed'. Its names are: compose, modify, read.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: step(manifest, "sort").update(
                access=["gmail.https://www.googleapis.com/auth/gmail.readonly"]
            ),
            "workflows.0.steps.0.access",
            "The service 'gmail' has no access named "
            "'https://www.googleapis.com/auth/gmail.readonly'. Its names are: compose, modify, "
            "read.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: step(manifest, "sort").update(access=["gmail"]),
            "workflows.0.steps.0.access",
            "'gmail' alone names no access, so the token would permit each thing that "
            "the sign-in grants. Write a dot and a name after it. Its names are: compose, "
            "modify, read.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: (
                fields(manifest)[0].update(type="github"),
                step(manifest, "sort").update(access=["github.repo"]),
            ),
            "workflows.0.steps.0.access",
            "The service 'github' has no access named 'repo'. Its names are: read, write.",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest.update(access=[]),
            "access",
            "'gmail' alone names no access, so the token would permit each thing that the "
            "sign-in grants. Write a dot and a name after it. Its names are: compose, modify, "
            "read.",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest.update(access=["gmail.read", "github"]),
            "access",
            "'github' names the service 'github', and the file watches 'gmail'. The watcher "
            "gets only the sign-in that the file polls. Name 'gmail', or remove the entry.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["needs"].append("summary"),
            "workflows.0.needs",
            "'summary' names a value that no input and no field gives",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "review").update(ask=["url"]),
            "workflows.0.steps.2.ask",
            "'url' names a value that no input, field or earlier output gives",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "review").update(ask=["started_at"]),
            "workflows.0.steps.2.ask",
            "'started_at' holds a value that an 'ask' step cannot show",
        ),
        (
            "peer-tracker.yaml",
            misspell_a_value_of_a_prompt_that_two_steps_use,
            "instructions.0.prompt",
            "'workflow.breif' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(
                outputs=[{"name": "verdict", "type": "text"}]
            ),
            "workflows.0.steps.0.outputs.0",
            "The step calls an instruction, and nothing gives its output 'verdict'.",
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
            lambda manifest: manifest["instructions"][0].update(prompt="Use {{ run.note }}."),
            "instructions.0.prompt",
            "'run' names nothing. A prompt or a value reads only record, workflow, workspace, "
            "now, duration and time.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(when="{{ record.missing < now }}"),
            "workflows.0.steps.0.when",
            "'record.missing' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(
                repeat={"until": "{{ workflow.title }}", "every": 1, "times": 2}
            ),
            "workflows.0.steps.1.repeat.until",
            "'workflow.title' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["steps"].append(
                {"name": "stop", "fail": "No {{ record.missing }}."}
            ),
            "workflows.0.steps.5.fail",
            "'record.missing' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["steps"].append(
                {"name": "stop", "fail": "Stop.", "announce": "Stopped."}
            ),
            "workflows.0.steps.5",
            "A 'fail' step ends the work. Remove 'announce'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(announce="{{ workflow.missing }}"),
            "workflows.0.steps.0.announce",
            "'workflow.missing' names a value",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(announce="{{ workspace.path }}"),
            "workflows.0.steps.0.announce",
            "'announce' cannot read 'workspace'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest)[3].update(type="mailgun"),
            "records.0.fields.3.type",
            "'mailgun' is a service that nobody signs in to",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].update(
                outputs=[{"name": "profile"}, {"name": "report", "type": "markdown"}]
            ),
            "instructions.0.outputs",
            "The instruction 'compare' has 2 'markdown' outputs: 'profile' and 'report'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].update(prompt="Use {{ record.profile."),
            "instructions.0.prompt",
            "Line 1 is not a template: ",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].update(
                prompt="{{ record.repo | nosuch }}"
            ),
            "instructions.0.prompt",
            "Line 1 is not a template: No filter named 'nosuch'. Correct it.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].update(
                prompt="{{ record.repo | regex_search('*') }}"
            ),
            "instructions.0.prompt",
            "Line 1: Druks cannot compile the pattern '*' (nothing to repeat",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["instructions"][0].update(prompt='{% include "other.md" %}'),
            "instructions.0.prompt",
            "Line 1 reads another template. Remove the line.",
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
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest["runs"].update(onSchedule="0 9 30 2 *"),
            "runs.onSchedule",
            "'0 9 30 2 *' never comes due",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(skipUnchanged=True),
            "workflows.0.runs.skipUnchanged",
            "The workflow 'compare_peer' has 'skipUnchanged' and no cron in 'onSchedule'.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["runs"].update(onSchedule="0 9 * * *", skipUnchanged=True),
            "runs.skipUnchanged",
            "The workflow 'osv-scan-dependencies' has 'skipUnchanged', and no field of its "
            "record tells whether a row changed. Only a field of the type 'repository' does.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(overlap=True),
            "workflows.0.runs.overlap",
            "The workflow 'compare_peer' works on the record 'Peer', and a row has one going "
            "run of a workflow at a time. Remove 'overlap'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: runs(manifest).update(overlap=False),
            "workflows.0.runs.overlap",
            "The workflow 'compare_peer' works on the record 'Peer', and a row has one going "
            "run of a workflow at a time. Remove 'overlap'.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: take_mail(
                manifest, runs={"onEvent": {"gmail.email_received": {}}, "overlap": True}
            ),
            "workflows.1.runs.overlap",
            "The workflow 'read_mail' works on the sign-in of a person, and a sign-in has one "
            "going run of a workflow at a time. Remove 'overlap'.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: take_mail(
                manifest, runs={"onEvent": {"gmail.email_received": {}}, "overlap": False}
            ),
            "workflows.1.runs.overlap",
            "The workflow 'read_mail' works on the sign-in of a person, and a sign-in has one "
            "going run of a workflow at a time. Remove 'overlap'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][1]["inputs"][0].update(type="number"),
            "workflows.1.inputs.0",
            "The add form of 'Peer' has the input 'brief' twice, with the types 'text' and "
            "'number'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][0]["inputs"].append(
                {"name": "wanted", "type": "Product", "many": True}
            ),
            "workflows.0.inputs.1",
            "The workflow 'compare_peer' runs 'onRecordAdd' and requires the input 'wanted', "
            "which holds rows of 'Product'. The add takes no rows, so no add can start the "
            "workflow. Make the input optional, or remove 'onRecordAdd'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: schedule(manifest, inputs=[{"name": "wanted", "type": "text"}]),
            "workflows.3.inputs.0",
            "The workflow 'check_daily' runs 'onSchedule' and requires the input 'wanted'. A "
            "tick gives no inputs, so no tick can start the workflow. Make the input optional, "
            "or remove 'onSchedule'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: schedule(
                manifest, "Product", needs=["wanted"], inputs=[OPTIONAL_WANTED]
            ),
            "workflows.3.needs",
            "The workflow 'check_daily' runs 'onSchedule' and needs 'wanted' from the input "
            "'wanted', which is no field of 'Product'. A tick gives no inputs, so the need is "
            "always empty, and no tick starts the workflow. Need a field of the record, or "
            "remove the need.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][1]["inputs"][0].pop("optional"),
            "workflows.1.inputs.0",
            "The workflow 'score_peer' runs 'onSchedule' and requires the input 'brief', which "
            "is no field of 'Peer'. A start at the time gives no inputs, so no start at the "
            "time can start the workflow. Make the input optional, or remove 'onSchedule'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                add_inboxes(manifest),
                schedule(manifest, "Inbox"),
                manifest["workflows"].append(
                    {
                        "name": "digest",
                        "runs": {"onWorkflowFinished": ["check_daily"]},
                        "steps": [{"name": "sum", "run": "true"}],
                    }
                ),
            ),
            "workflows.4.runs.onWorkflowFinished",
            "The workflow 'digest' has no record and runs after 'check_daily', whose rows of "
            "'Inbox' hold a sign-in.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: fields(manifest).append({"name": "account", "type": "gmail"}),
            "records.0.fields.5",
            "The field 'account' is typed with the service 'gmail' and is no key.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                add_inboxes(manifest),
                fields(manifest).append({"name": "inbox", "type": "Inbox"}),
            ),
            "records.0.fields.5.type",
            "'inbox' is typed with the record 'Inbox', and the key of 'Inbox' is a sign-in.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: manifest["workflows"][0]["steps"][0].update(
                outputs=[{"name": "account", "value": "me@example.com"}]
            ),
            "workflows.0.steps.0",
            "The output 'account' would give a sign-in",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                inputs=[{"name": "me", "type": "gmail", "optional": True, "default": "a@b.c"}]
            ),
            "inputs.0.default",
            "The input 'me' is typed with the service 'gmail' and has a default.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                inputs=[{"name": "me", "type": "gmail", "many": True, "optional": True}]
            ),
            "inputs.0.many",
            "The input 'me' is typed with the service 'gmail' and holds more than one sign-in.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: (
                manifest["records"][0]["fields"][0].update(name="repo"),
                manifest["workflows"][0]["runs"].update(onEvent={"github.repo_pushed": {}}),
            ),
            "workflows.0.runs.onEvent",
            "The workflow 'sort_mail' runs 'onEvent', and the rows of 'Mailbox' hold a sign-in.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: (
                manifest["records"].append(
                    {"name": "Item", "fields": [{"name": "code", "type": "slug", "key": True}]}
                ),
                manifest["records"][0]["fields"].append(
                    {"name": "items", "type": "Item", "many": True}
                ),
            ),
            "records.0.fields.1",
            "The field 'items' lists the record 'Item', and the key of 'Mailbox' is a sign-in.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: (
                manifest["records"].append(
                    {"name": "Project", "fields": [{"name": "code", "type": "slug", "key": True}]}
                ),
                manifest["records"][0]["fields"].append({"name": "project", "type": "Project"}),
                manifest["workflows"][0]["runs"].update(onRecordChange=["Project"]),
            ),
            "workflows.0.runs.onRecordChange",
            "The workflow 'sort_mail' runs 'onRecordChange' on 'Project', and the rows of "
            "'Mailbox' hold a sign-in.",
        ),
        (
            "mailgun.yaml",
            lambda manifest: manifest.update(name="gmail"),
            "name",
            "Druks has a service with the slug 'gmail'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: listen_to(
                manifest, {"github.repo_pushed": {"when": "{{ event.branch == 'main' }}"}}
            ),
            "workflows.2.runs.onEvent.github.repo_pushed.when",
            "The event 'github.repo_pushed' has no field 'branch'. Its fields are: paths, repo, "
            "to_default_branch.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                runs={"onEvent": {"cloudflare.deployed": {"actor": "{{ event.sender }}"}}}
            ),
            "runs.onEvent.cloudflare.deployed.actor",
            "Only an event from a webhook takes 'actor'. Remove 'actor'.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: listen_to(manifest, {"workflow.finished": {}}),
            "workflows.2.runs.onEvent",
            "'workflow.finished' names no event. Name an event that a webhook of Druks "
            "publishes, such as github.repo_pushed, or the event of a Watcher file.",
        ),
        (
            "peer-tracker.yaml",
            push_with_branch,
            "workflows.2.inputs.0",
            "The workflow 'publish_site' runs 'onEvent' on 'github.repo_pushed' and requires the "
            "input 'branch', which is no field of 'Peer'. The event has no field 'branch'",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                push_with_branch(manifest, optional=True),
                manifest["workflows"][2].update(needs=["branch"]),
            ),
            "workflows.2.needs",
            "The workflow 'publish_site' runs 'onEvent' on 'github.repo_pushed' and needs 'branch' "
            "from the input 'branch', which is no field of 'Peer'. The event has no field "
            "'branch', so the need is always empty",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                manifest["workflows"][2]
                .setdefault("inputs", [])
                .append({"name": "writer", "type": "agent", "optional": True}),
                manifest["workflows"][2].update(needs=["writer"]),
            ),
            "workflows.2.needs",
            "The workflow 'publish_site' runs 'onEvent' on 'github.repo_pushed' and needs 'writer' "
            "from the input 'writer', which is no field of 'Peer'. An event gives an agent only "
            "through a line of 'inputs', so the need is always empty, and no "
            "'github.repo_pushed' starts the workflow. Give 'writer' a line in the 'inputs' of "
            "the event, or remove the need.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: listen_to(manifest, {"slack.bot_joined": {}}),
            "workflows.2.runs.onEvent.slack.bot_joined",
            "The event 'slack.bot_joined' has no field with the name of the key of the "
            "record 'Peer'",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: (
                manifest.update(inputs=[{"name": "me", "type": "gmail", "optional": True}]),
                manifest["steps"][0].update(access=["gmail.read"]),
            ),
            "steps.0.access",
            "Nothing gives the box a sign-in to 'gmail'.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["steps"][0].update(access=["github.read"]),
            "steps.0.access",
            "Nothing gives the box a sign-in to 'github'. A box gets the sign-in that the key "
            "of the record holds when the key is typed with the service, the input typed with "
            "the service of a workflow that takes the event of a watcher on a sign-in, or such "
            "an input of a Step file. Each other workflow with no record gets no sign-in, "
            "because each person who can use it sees its runs. For GitHub, a field or an input "
            "of the type 'repository' also gives the box a token, for that repository.",
        ),
        (
            "acme-new-orders.yaml",
            lambda manifest: (manifest.pop("run"), manifest.update(call="acme_orders.list_orders")),
            "call",
            "The client of the Service file 'acme_orders' has no watcher call. Remove 'call', and "
            "in 'run' write Python that defines async def poll(client, position).",
        ),
        (
            "gmail-watch-inbox.yaml",
            lambda manifest: manifest["emits"].update(name="slack.bot_joined"),
            "emits.name",
            "A webhook of Druks publishes the event 'slack.bot_joined'.",
        ),
        (
            "cloudflare-watch-deploys.yaml",
            lambda manifest: manifest["emits"].update(name="gmail.email_received"),
            "emits.name",
            "The Watcher file 'gmail-watch-inbox' emits the event 'gmail.email_received' too.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: listen_to(manifest, {"gmail.email_received": {}}),
            "workflows.2.runs.onEvent",
            "The workflow 'publish_site' runs 'onEvent' on gmail.email_received, of a watcher "
            "on each sign-in to gmail, and it has the record 'Peer'. A run on such an event is "
            "a run on the sign-in. Remove 'record' from 'publish_site'",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(runs={"onEvent": {"gmail.email_received": {}}}),
            "runs.onEvent",
            "The workflow 'osv-scan-dependencies' runs 'onEvent' on gmail.email_received, of a "
            "watcher on each sign-in to gmail, and it has 0 inputs typed with such a service.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                agent="{{ workflow.name }}", inputs=[{"name": "name", "type": "text"}]
            ),
            "agent",
            "The input 'name' does not give one agent.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                manifest["workflows"][0].update(agent="release-manager"),
                manifest["instructions"][0].update(skills=["pricing-research"]),
            ),
            "workflows.0.steps.0.instruction",
            "The workflow has the agent 'release-manager', and the instruction 'compare' has "
            "'skills'. The agent brings the skills",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                manifest["workflows"][0].update(agent="release-manager"),
                step(manifest, "tabulate").update(services=[]),
            ),
            "workflows.0.steps.1.services",
            "The step has 'services', and no agent answers it.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: (
                manifest["workflows"][0].update(agent="release-manager"),
                step(manifest, "publish").update(services=["github"]),
            ),
            "workflows.0.steps.3.services",
            "The step has 'services', and no agent answers it.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "compare").update(services=["github"]),
            "workflows.0.steps.0.services",
            "The step has 'services', and the workflow has no 'agent'.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.update(call="acme.get_item"),
            "call",
            "The client of 'acme' has no watcher call 'get_item'. A client names each call "
            "that a file can make. Its watcher calls are: list_new_items.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.pop("with"),
            "with",
            "'with' does not fit acme.list_new_items: missing a required argument: 'folder'. "
            "Give each argument that the call requires, and no argument that it does not take.",
        ),
        (
            "ledger-list-new-items.yaml",
            lambda manifest: manifest.update(watches="notary", call="notary.list_new_items"),
            "watches",
            "The service 'notary' has no client, so a watcher cannot poll it. Watch another "
            "service.",
        ),
        (
            "acme-list-new-items.yaml",
            lambda manifest: manifest.update(access=["acme.write"]),
            "access",
            "The service 'acme' has no access named 'write'. Its names are: read.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: call(manifest, "notary.get_item", item_id="x"),
            "steps.0.call",
            "'notary' names no service with a client. Name a service of Druks whose client a "
            "step can call.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: call(manifest, "ledger.list_new_items", folder="x"),
            "steps.0.call",
            "The client of 'ledger' has no step call 'list_new_items'. A client names each "
            "call that a file can make. Its step calls are: delete_item, get_item, upload.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: call(manifest, "ledger.get_item"),
            "steps.0.with",
            "'with' does not fit ledger.get_item: missing a required argument: 'item_id'. Give "
            "each argument that the call requires, and no argument that it does not take.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: call(
                manifest,
                "ledger.get_item",
                item_id="x",
                query={"labels": [3, "{{ workflow.label }}"]},
            ),
            "steps.0.with.query.labels.1",
            "'workflow.label' names a value that no input, field or earlier output gives.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: manifest["workflows"][0].update(
                steps=[{"name": "sort", "call": "gmail.get_item", "with": {"item_id": "x"}}]
            ),
            "workflows.0.steps.0.access",
            "People sign in to 'gmail', and the step has no 'access'. The call acts with a "
            "sign-in, and 'access' names what the call needs of it. Add 'access' with one of: "
            "gmail.compose, gmail.modify, gmail.read.",
        ),
        (
            "mailbox.yaml",
            lambda manifest: manifest["workflows"][0].update(
                steps=[
                    {
                        "name": "sort",
                        "call": "gmail.get_item",
                        "access": ["acme.read"],
                        "with": {"item_id": "x"},
                    }
                ]
            ),
            "workflows.0.steps.0.access",
            "'acme.read' names the service 'acme', and the step calls 'gmail'. The call gets "
            "only the sign-in to 'gmail'. Name 'gmail', or remove the entry.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: manifest["workflows"][1]["steps"].append(
                {
                    "name": "read",
                    "call": "gmail.get_item",
                    "access": ["gmail.read"],
                    "with": {"item_id": "x"},
                }
            ),
            "workflows.1.steps.1.call",
            "People sign in to 'gmail', and nothing gives the step a sign-in. The step gets one "
            "from its 'actor', from the key of the record, or from the input of a workflow on a "
            "sign-in. Add 'actor'.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                steps=[
                    {
                        "name": "scan",
                        "call": "ledger.get_item",
                        "access": ["ledger"],
                        "with": {"item_id": "x"},
                    }
                ]
            ),
            "steps.0.access",
            "People do not sign in to 'ledger', so Druks makes the call with the client of its "
            "card. Remove 'access'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "draft").update(
                outputs=[{"name": "subject", "type": "text", "value": "{{ workflow.sender }}"}]
            ),
            "workflows.0.steps.0.outputs.0.value",
            "'workflow.sender' names a value that no input, field or earlier output gives.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(
                instructions=[{"name": "sum_up", "prompt": "Sum up {{ workflow.report }}."}],
                steps=[{"name": "scan", "instruction": "sum_up"}],
            ),
            "instructions.0.prompt",
            "'workflow.report' names a value that no input, field or earlier output gives.",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: schedule(manifest, runs={"onSchedule": "0 9 30 2 *"}),
            "workflows.3.runs.onSchedule",
            "'0 9 30 2 *' never comes due",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["steps"][0].update(announce="Scanned."),
            "steps.0.announce",
            "Only an App file takes 'announce'. Remove 'announce'.",
        ),
    ],
)
def test_the_check_refuses_a_name_that_nothing_gives(tmp_path, name, change, key, reason):
    paths = write_installation(tmp_path, name, change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value).startswith(f"{tmp_path / name}: {key}: {reason}")
    assert len(str(refused.value).splitlines()) == 1


async def make_a_client_from_nothing(cls) -> ItemsClient:
    return ItemsClient()


async def make_a_client_from_a_sign_in_and_a_session(cls, connection, session) -> ItemsClient:
    return ItemsClient()


async def make_a_client_from_a_sign_in(cls, connection) -> ItemsClient:
    return ItemsClient()


async def make_a_client_from_a_sign_in_by_keyword(cls, *, connection) -> ItemsClient:
    return ItemsClient()


async def make_a_client_with_a_name_that_its_module_lacks(
    cls,
    connection: "Connection",  # noqa: F821
) -> ItemsClient:
    """A module that imports Connection only for type checking has none when it runs."""
    return ItemsClient()


def poll_with_a_package(manifest):
    """The watcher polls with a function of a package in place of its call."""
    del manifest["call"]
    manifest["run"] = "from acme_items.watchers import poll\n"


@pytest.mark.parametrize(
    ("watches", "make_a_client", "key", "reason"),
    [
        (
            "acme",
            make_a_client_from_nothing,
            "watches",
            "People sign in to 'acme', so Druks polls each sign-in with the client that "
            "get_client(connection) makes. The get_client of 'acme' takes nothing. Watch "
            "another service.",
        ),
        (
            "acme",
            make_a_client_from_a_sign_in_and_a_session,
            "watches",
            "People sign in to 'acme', so Druks polls each sign-in with the client that "
            "get_client(connection) makes. The get_client of 'acme' takes connection, session. "
            "Watch another service.",
        ),
        (
            "acme",
            make_a_client_from_a_sign_in_by_keyword,
            "watches",
            "People sign in to 'acme', so Druks polls each sign-in with the client that "
            "get_client(connection) makes. The get_client of 'acme' takes connection only as a "
            "keyword argument. Watch another service.",
        ),
        (
            "acme",
            make_a_client_with_a_name_that_its_module_lacks,
            "call",
            "Druks cannot read the annotations of the get_client of 'acme': name 'Connection' is "
            "not defined. Import each name that they use at run time, not only for type checking.",
        ),
        (
            "ledger",
            make_a_client_from_a_sign_in,
            "watches",
            "People do not sign in to 'ledger', so Druks polls its card with the client that "
            "get_client() makes. The get_client of 'ledger' takes connection. Watch another "
            "service.",
        ),
    ],
)
def test_the_check_refuses_a_watcher_of_a_client_that_druks_cannot_make(
    tmp_path, monkeypatch, watches, make_a_client, key, reason
):
    monkeypatch.setattr(service_registry.get(watches), "get_client", classmethod(make_a_client))
    name = f"{watches}-list-new-items.yaml"

    with pytest.raises(ManifestError) as refused:
        check_manifests(write_installation(tmp_path))

    assert str(refused.value) == f"{tmp_path / name}: {key}: {reason}"


@pytest.mark.parametrize(
    ("action", "output", "key", "reason"),
    [
        (
            {"run": "true"},
            {"from": "title"},
            "steps.0",
            "Only a step with 'call' can take an answer key with 'from'.",
        ),
        (
            {"call": "ledger.get_item", "with": {"item_id": "x"}},
            {"from": "title", "value": "Invoice"},
            "steps.0",
            "The output 'label' has both 'from' and 'value'.",
        ),
        (
            {"call": "ledger.delete_item", "with": {"item_id": "x"}},
            {},
            "steps.0.outputs",
            "ledger.delete_item gives no answer. Remove 'outputs'.",
        ),
        (
            {"call": "ledger.get_item", "with": {"item_id": "x"}},
            {"type": "file", "value": "Invoice"},
            "steps.0",
            "The output 'label' is a file and has a 'value'. Remove the 'value'.",
        ),
    ],
)
def test_the_check_refuses_an_output_that_the_step_cannot_take(
    tmp_path, action, output, key, reason
):
    scan = {"name": "scan", **action, "outputs": [{"name": "label", "type": "text", **output}]}
    path = write_manifest(
        tmp_path, "osv-scan-dependencies.yaml", lambda manifest: manifest.update(steps=[scan])
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value).startswith(f"{path}: {key}: {reason}")


@pytest.mark.parametrize(
    "value",
    [
        "poster.png",
        "{{ record.company }}",
        "{{ record.asset.name }}",
        "{{ record.parent.parent.asset }}",
        "file: {{ record.asset }}",
        "{{ record.asset }}{{ record.asset }}",
        "{{ record.asset | string }}",
        {"id": "{{ record.asset.id }}"},
    ],
)
def test_a_file_argument_needs_one_expression_that_reads_a_file(tmp_path, value):
    def upload(manifest):
        fields(manifest).extend(
            [{"name": "asset", "type": "file"}, {"name": "parent", "type": "Lead"}]
        )
        manifest["workflows"][0]["steps"].append(
            {"name": "upload", "call": "ledger.upload", "with": {"file": value}}
        )

    path = write_manifest(tmp_path, "lead-desk.yaml", upload)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.0.steps.3.with.file: ledger.upload takes a file for 'file'. "
        "Give one expression that reads a file field, a file input or an earlier file output."
    )


def test_a_file_argument_reads_no_output_of_a_later_step(tmp_path):
    def upload(manifest):
        inputs(manifest).append({"name": "poster", "type": "text", "optional": True})
        manifest["workflows"][0]["steps"] += [
            {"name": "send_it", "call": "ledger.upload", "with": {"file": "{{ workflow.poster }}"}},
            {"name": "draw", "run": "true", "outputs": [{"name": "poster", "type": "file"}]},
        ]

    path = write_manifest(tmp_path, "lead-desk.yaml", upload)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.0.steps.3.with.file: ledger.upload takes a file for 'file'. Give "
        "one expression that reads a file field, a file input or an earlier file output."
    )


def test_the_check_refuses_a_step_call_of_a_client_that_druks_cannot_make(tmp_path, monkeypatch):
    get_client = classmethod(make_a_client_from_a_sign_in)
    monkeypatch.setattr(service_registry.get("ledger"), "get_client", get_client)
    name = "osv-scan-dependencies.yaml"
    path = write_manifest(tmp_path, name, lambda manifest: call(manifest, "ledger.get_item"))

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: steps.0.call: People do not sign in to 'ledger', so Druks makes the call "
        "with the client that get_client() makes. The get_client of 'ledger' takes connection. "
        "Call another service."
    )


class ZonesClient(AsyncCloudflare):
    """The client of a library. In the library itself, ``calls`` is a part of its API."""

    calls = ("count_zones",)

    async def count_zones(self) -> dict:
        return {}


async def make_the_client_of_a_library(cls) -> AsyncCloudflare:
    return AsyncCloudflare(api_token="token")


async def make_a_client_of_a_library_that_names_a_call(cls) -> ZonesClient:
    return ZonesClient(api_token="token")


def call_cloudflare(manifest):
    manifest["workflows"].append(
        {"name": "count_zones", "steps": [{"name": "count", "call": "cloudflare.count_zones"}]}
    )


def test_the_check_finds_no_call_on_the_client_of_a_library(tmp_path, monkeypatch):
    monkeypatch.setattr(
        service_registry.get("cloudflare"), "get_client", classmethod(make_the_client_of_a_library)
    )
    path = write_manifest(tmp_path, "lead-desk.yaml", call_cloudflare)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.1.steps.0.call: The client of 'cloudflare' has no step call "
        "'count_zones'. A client names each call that a file can make. Its step calls are: none."
    )


def test_the_check_takes_a_call_that_the_client_of_a_library_names(tmp_path, monkeypatch):
    monkeypatch.setattr(
        service_registry.get("cloudflare"),
        "get_client",
        classmethod(make_a_client_of_a_library_that_names_a_call),
    )

    check_manifests([write_manifest(tmp_path, "lead-desk.yaml", call_cloudflare)])


def test_the_check_reads_the_annotations_of_get_client_only_for_a_call(tmp_path, monkeypatch):
    monkeypatch.setattr(
        service_registry.get("acme"),
        "get_client",
        classmethod(make_a_client_with_a_name_that_its_module_lacks),
    )

    check_manifests(write_installation(tmp_path, "acme-list-new-items.yaml", poll_with_a_package))


# The script of a watcher, which printed its answer on stdout.
SCRIPT = """echo '{"position": null, "events": []}'\n"""
# The parser of Python stops at this many levels.
DEEP_CODE = "rows = " + "not " * 20_000 + "1\n"


def test_the_start_refuses_an_installed_watcher_that_keeps_its_shell(tmp_path):
    installation = tmp_path / "manifests"
    installation.mkdir()
    path = write_manifest(
        installation,
        "gmail-watch-inbox.yaml",
        lambda manifest: manifest.update(shell="bash", run=SCRIPT),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([], installation=installation)

    assert str(refused.value) == (
        f"{path}: shell: The format has no key 'shell' here. Remove the key, or correct its name."
    )


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        (SCRIPT, "Line 1 is not Python: invalid syntax."),
        (
            "async def list_mail(gmail, position):\n    return position, []\n",
            "The code defines no poll at its top level.",
        ),
        (
            "def poll(gmail, position):\n    return position, []\n",
            "Line 1 defines poll with no async, and Druks awaits poll.",
        ),
        (
            DEEP_CODE,
            "The code holds too many expressions inside each other for Python to read.",
        ),
    ],
)
def test_the_command_says_to_write_poll_for_a_watcher_with_no_async_poll(
    tmp_path, monkeypatch, run, reason
):
    path = write_manifest(
        tmp_path, "gmail-watch-inbox.yaml", lambda manifest: manifest.update(run=run)
    )
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    assert str(exited.value.code) == (
        f"druks check manifest:\n{path}: run: {reason} Write Python that defines async def "
        "poll(client, position)."
    )


@pytest.mark.parametrize("name", ["poll", "list_orders as poll"])
def test_the_command_counts_only_the_import_of_poll_as_used(tmp_path, monkeypatch, capsys, name):
    # No package acme_orders is installed, and the command imports none.
    imported = f"from acme_orders.watchers import {name}\n"
    path = write_manifest(
        tmp_path, "gmail-watch-inbox.yaml", lambda manifest: manifest.update(run=imported)
    )
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])
    cli.main()
    assert capsys.readouterr().out == f"{path}: ok\n"

    write_manifest(
        tmp_path,
        "gmail-watch-inbox.yaml",
        lambda manifest: manifest.update(run=f"import os\n\n{imported}"),
    )
    with pytest.raises(SystemExit) as exited:
        cli.main()

    [refusal] = str(exited.value.code).splitlines()[1:]
    assert refusal.startswith(f"{path}: run: Line 1: ruff F401: `os` imported but unused")


def use_a_step_file_as_a_user(manifest):
    del step(manifest, "draft")["instruction"]
    step(manifest, "draft").update(uses="wrangler-deploy-repo", actor="owner")


def call_as_a_user(manifest):
    send = step(manifest, "send")
    del send["run"]
    send.update(call="acme.get_item", access=["acme.read"], actor="boss")
    send["with"] = {"item_id": "1"}


def act_as_a_user_with_no_record(manifest):
    workflow = manifest["workflows"][0]
    del workflow["record"]
    workflow.update(runs={"onDemand": True}, steps=[step(manifest, "send")])


@pytest.mark.parametrize(
    ("name", "change", "key", "reason"),
    [
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "send").update(actor="boss"),
            "workflows.0.steps.2.actor",
            "'boss' names no field of the record and no input of the workflow. Name a field "
            "or an input of the type 'user'.",
        ),
        (
            "lead-desk.yaml",
            call_as_a_user,
            "workflows.0.steps.2.actor",
            "'boss' names no field of the record and no input of the workflow. Name a field "
            "or an input of the type 'user'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "send").update(actor="company"),
            "workflows.0.steps.2.actor",
            "'company' has the type 'text', and a step acts only as a user of Druks. Give "
            "'company' the type 'user', or name a field or an input that has it.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "send").pop("access"),
            "workflows.0.steps.2",
            "The step has 'actor' and no 'access'. A step acts as a user with the sign-in of "
            "that user to each service of 'access'. Add 'access', or remove 'actor'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: step(manifest, "review").update(actor="owner"),
            "workflows.0.steps.1",
            "The step has 'actor' and 'ask'. An 'ask' step has no box, so it holds the "
            "sign-in of no user. Remove 'actor'.",
        ),
        (
            "lead-desk.yaml",
            use_a_step_file_as_a_user,
            "workflows.0.steps.0",
            "The step has 'actor' and 'uses'. The file that 'uses' names runs in a box of its "
            "own. Only a step with 'run', 'instruction' or 'call' acts as a user. Remove "
            "'actor', or write the step with 'run', 'instruction' or 'call'.",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(actor="owner"),
            "actor",
            "The format has no key 'actor' here. Remove the key, or correct its name.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: fields(manifest)[0].update(type="gmail"),
            "workflows.0.steps.2.actor",
            "The step has 'actor', and the key of 'Lead' is a sign-in. A run on such a row "
            "acts as the person who signed in already. Remove 'actor', or use another record.",
        ),
        (
            "lead-desk.yaml",
            act_as_a_user_with_no_record,
            "workflows.0",
            "The step 'send' acts as a user, and the workflow has no 'record' to show its "
            "question to that user on. Add 'record', or remove 'actor'.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["steps"][0].update(actor="owner", access=["gmail.compose"]),
            "steps",
            "The step 'scan' acts as a user, and a Workflow file has no record to show its "
            "question to that user on. Remove 'actor'. Give an App file a workflow on a "
            "record with this step.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: fields(manifest)[1].update(many=True),
            "records.0.fields.1",
            "'owner' has the type 'user' and 'many'. A value of the type 'user' holds one "
            "user of Druks. Remove 'many'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: fields(manifest)[1].update(choices=["ana"]),
            "records.0.fields.1",
            "'owner' has 'choices' and the type 'user'. Each choice is a text, and a value of "
            "that type is none. Remove 'choices', or remove 'type'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: (fields(manifest)[0].pop("key"), fields(manifest)[1].update(key=True)),
            "records.0.fields.1",
            "The field 'owner' has 'key' and the type 'user'. A row belongs to each person "
            "who can use the app, and no user names it. Remove 'key', and give the record a "
            "key of another type.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: fields(manifest).append(
                {"name": "asset", "type": "file", "many": True}
            ),
            "records.0.fields.3",
            "'asset' has the type 'file' and 'many'. A value of the type 'file' holds one "
            "file. Remove 'many'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: (
                fields(manifest)[0].pop("key"),
                fields(manifest).append({"name": "asset", "type": "file", "key": True}),
            ),
            "records.0.fields.3",
            "The field 'asset' has 'key' and the type 'file'. A key names the row in a text, "
            "and a file is no text. Remove 'key', and give the record a key of another type.",
        ),
        # The field gives the type of an output with only a name.
        (
            "lead-desk.yaml",
            lambda manifest: (
                fields(manifest).append({"name": "asset", "type": "file"}),
                step(manifest, "send").update(outputs=[{"name": "asset", "value": "out.png"}]),
            ),
            "workflows.0.steps.2",
            "The output 'asset' is a file and has a 'value'. Remove the 'value'.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: (
                fields(manifest).append({"name": "asset", "type": "file"}),
                manifest["workflows"][0]["steps"].append(
                    {
                        "name": "fetch",
                        "call": "ledger.get_item",
                        "with": {"item_id": "x"},
                        "outputs": [{"name": "asset"}],
                    }
                ),
            ),
            "workflows.0.steps.3",
            "The output 'asset' is a file, but ledger.get_item gives no file. "
            "Remove the output or call a method that gives a file.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest.update(inputs=[{"name": "report", "type": "file"}]),
            "inputs.0.type",
            "'report' has the type 'file', and a Workflow file holds no file. Druks stores each "
            "file for an app, and a Workflow file belongs to none. Give 'report' another type, "
            "or move it to a workflow of an App file.",
        ),
        (
            "osv-scan-dependencies.yaml",
            lambda manifest: manifest["steps"][0].update(
                outputs=[{"name": "findings", "fields": [{"name": "report", "type": "file"}]}]
            ),
            "steps.0.outputs.0.fields.0.type",
            "'report' has the type 'file', and a Workflow file holds no file. Druks stores each "
            "file for an app, and a Workflow file belongs to none. Give 'report' another type, "
            "or move it to a workflow of an App file.",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest["outputs"][0].update(type="file"),
            "outputs.0.type",
            "'url' has the type 'file', and a Step file holds no file. Druks stores each file "
            "for an app, and a Step file belongs to none. Give 'url' another type, or move it "
            "to a workflow of an App file.",
        ),
        (
            "lead-desk.yaml",
            lambda manifest: manifest["records"][0].update(name="User"),
            "records.0.name",
            "A record cannot take the name 'User'. Druks keeps the name for a user of Druks, "
            "the type 'user'. Give the record another name.",
        ),
    ],
)
def test_the_check_refuses_a_user_or_an_actor_that_the_format_does_not_take(
    tmp_path, name, change, key, reason
):
    path = write_manifest(tmp_path, name, change)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == f"{path}: {key}: {reason}"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda manifest: fields(manifest)[-1].update(of=[]), "Name at least one field in 'of'"),
        (lambda manifest: fields(manifest)[-1].update(of=["body"]), "'body' is no plain field"),
        (
            lambda manifest: (
                fields(manifest)[-1].update(of=["reply", "owner"]),
                step(manifest, "review")["ask"].append("owner"),
            ),
            "An approval cannot cover the user field 'owner'. Remove it from 'of'.",
        ),
        (
            lambda manifest: fields(manifest)[-1].update(of=["approval"]),
            "'approval' is no plain field",
        ),
        (
            lambda manifest: (
                manifest["records"].append(
                    {"name": "Post", "fields": [{"name": "title", "type": "text", "key": True}]}
                ),
                fields(manifest)[-1].update(of=["posts"]),
                fields(manifest).append({"name": "posts", "type": "Post", "many": True}),
            ),
            "'posts' is no plain field",
        ),
        (
            lambda manifest: step(manifest, "review").update(approves="reply"),
            "'reply' is no approval field",
        ),
        (
            lambda manifest: fields(manifest)[-1].update(of=["reply", "company"]),
            "Add 'company' to 'ask'",
        ),
        (
            lambda manifest: fields(manifest)[-1].update(editable=True),
            "An approval cannot be a key or an editable field",
        ),
        (
            lambda manifest: manifest["workflows"][0]["inputs"].append({"name": "approval"}),
            "The input 'approval' names an approval field",
        ),
        (
            lambda manifest: step(manifest, "send").update(
                outputs=[{"name": "approval", "value": "yes"}]
            ),
            "The output 'approval' names an approval field",
        ),
        (
            lambda manifest: manifest["instructions"][0]["outputs"].append({"name": "approval"}),
            "The output 'approval' names an approval field",
        ),
    ],
)
def test_the_check_refuses_an_approval_that_the_person_cannot_give(tmp_path, change, reason):
    def declare_approval(manifest):
        fields(manifest).append({"name": "approval", "type": "approval", "of": ["reply"]})
        step(manifest, "review").update(approves="approval")
        change(manifest)

    path = write_manifest(tmp_path, "lead-desk.yaml", declare_approval)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert reason in str(refused.value)


def test_an_output_that_names_an_approval_takes_no_refusal_of_its_type(tmp_path):
    """The step cannot write the approval at all, so its type and its value do not matter."""

    def write_the_approval(manifest):
        fields(manifest).append({"name": "approval", "type": "approval", "of": ["reply"]})
        step(manifest, "review").update(approves="approval")
        step(manifest, "send").update(
            outputs=[{"name": "approval", "type": "file", "value": "{{ record.company }}"}]
        )

    path = write_manifest(tmp_path, "lead-desk.yaml", write_the_approval)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.0.steps.2: The output 'approval' names an approval field. Only a "
        "script can empty it. Give the output only a name and print null."
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            lambda app: fields(app)[-1].update(key=True),
            "Druks fills the guest field 'sender'. Remove 'key'.",
        ),
        (lambda app: fields(app)[-1].update(many=True), "holds one guest. Remove 'many'."),
        (
            lambda app: fields(app)[-1].update(choices=["Ana"]),
            "Druks fills the guest field 'sender'. Remove 'choices'.",
        ),
        (
            lambda app: fields(app)[-1].update(editable=True),
            "Druks fills the guest field 'sender'. Remove 'editable'.",
        ),
        (
            lambda app: fields(app).append({"name": "buyer", "type": "guest"}),
            "Keep one guest field.",
        ),
        (
            lambda app: fields(app).append(
                {"name": "reviewed", "type": "approval", "of": ["sender"]}
            ),
            "An approval cannot cover the guest field 'sender'. Remove it from 'of'.",
        ),
        (
            lambda app: step(app, "send").update(actor="sender"),
            "'sender' has the type 'guest', and a step acts only as a user of Druks.",
        ),
        (
            lambda app: app["workflows"][0]["inputs"].append({"name": "sender"}),
            "The input 'sender' names a guest field. Remove the input.",
        ),
        (
            lambda app: app["workflows"][0]["inputs"].append({"name": "other", "type": "guest"}),
            "Only a field of a record can have the type 'guest'. Use another type.",
        ),
        (
            lambda app: app["workflows"][0].update(outputs=[{"name": "other", "type": "guest"}]),
            "Only a field of a record can have the type 'guest'. Use another type.",
        ),
        (
            lambda app: app["workflows"][0].update(outputs=[{"name": "sender"}]),
            "The output 'sender' names a guest field. Remove the output.",
        ),
        (
            lambda app: step(app, "send").update(outputs=[{"name": "sender"}]),
            "A step cannot write the guest field 'sender'. Remove it from the output.",
        ),
    ],
)
def test_the_check_refuses_an_invalid_guest_field_or_use(tmp_path, change, reason):
    def declare_guest(app):
        fields(app).append({"name": "sender", "type": "guest"})
        change(app)

    path = write_manifest(tmp_path, "lead-desk.yaml", declare_guest)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    [refusal] = str(refused.value).splitlines()
    assert reason in refusal


def test_the_check_refuses_a_guest_field_that_nothing_fills(tmp_path):
    def change(manifest):
        list_features(manifest, key=True)
        manifest["records"][2]["fields"].append({"name": "sender", "type": "guest"})

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert "records.2.fields: Nothing fills the guest field 'sender'." in str(refused.value)


def test_a_step_cannot_write_a_guest_field_in_a_list_of_rows(tmp_path):
    def change(manifest):
        list_features(manifest, key=True)
        manifest["records"][2]["fields"].append({"name": "sender", "type": "guest"})
        step(manifest, "tabulate")["outputs"][0]["value"] = [{"title": "app", "sender": "Ana"}]

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert "value.0.sender: A step cannot write the guest field 'sender'." in str(refused.value)


@pytest.mark.parametrize("target", ["missing", "review", "send"])
def test_request_changes_names_a_step_above_its_ask_step(tmp_path, target):
    path = write_manifest(
        tmp_path, "lead-desk.yaml", lambda app: step(app, "review").update(requestChanges=target)
    )

    with pytest.raises(ManifestError, match=f"'{target}' names no step above 'review'"):
        check_manifests([path])


LOOKUP_ONCE = {
    "name": "lookup",
    "call": "gmail.get_item",
    "with": {"item_id": "x"},
    "actor": "owner",
    "access": ["gmail.read"],
    "once": True,
}


@pytest.mark.parametrize("target", ["draft", "lookup"])
def test_request_changes_refuses_a_call_with_once_that_it_runs_again(tmp_path, target):
    def add_call(app):
        app["workflows"][0]["steps"].insert(1, LOOKUP_ONCE)
        step(app, "review").update(requestChanges=target)

    path = write_manifest(tmp_path, "lead-desk.yaml", add_call)

    with pytest.raises(ManifestError, match=r"steps\.1\.once: The step 'lookup' has 'once: true'"):
        check_manifests([path])


def test_request_changes_takes_a_call_with_once_above_the_step_that_it_names(tmp_path):
    def add_call(app):
        app["workflows"][0]["steps"].insert(0, LOOKUP_ONCE)
        step(app, "review").update(requestChanges="draft")

    check_manifests([write_manifest(tmp_path, "lead-desk.yaml", add_call)])


@pytest.mark.parametrize(
    "entry",
    [
        lambda app: app["workflows"][0]["inputs"],
        lambda app: app["workflows"][0].setdefault("outputs", []),
        lambda app: step(app, "send").setdefault("outputs", []),
        lambda app: app["instructions"][0]["outputs"],
    ],
    ids=["input", "workflow-output", "step-output", "instruction-output"],
)
def test_a_workflow_with_request_changes_takes_no_input_and_no_output_named_note(tmp_path, entry):
    def use_note(app):
        step(app, "review").update(requestChanges="draft")
        entry(app).append({"name": "note", "type": "text", "optional": True})

    path = write_manifest(tmp_path, "lead-desk.yaml", use_note)

    with pytest.raises(ManifestError, match="cannot take the name 'note' in a workflow with"):
        check_manifests([path])


def test_a_workflow_with_request_changes_takes_no_record_with_a_field_named_note(tmp_path):
    def use_note(app):
        step(app, "review").update(requestChanges="draft")
        fields(app).append({"name": "note", "type": "text"})

    path = write_manifest(tmp_path, "lead-desk.yaml", use_note)

    with pytest.raises(
        ManifestError, match=r"workflows\.0\.record: A field of the record cannot take the name"
    ):
        check_manifests([path])


def test_a_start_reads_no_note_of_request_changes(tmp_path):
    def need_the_note(app):
        step(app, "review").update(requestChanges="draft")
        app["workflows"][0]["needs"] = ["note"]

    path = write_manifest(tmp_path, "lead-desk.yaml", need_the_note)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.0.needs: 'note' names a value that no input and no field gives. "
        "Name an input of the workflow or a field of its record."
    )


def test_each_step_reads_the_note_only_in_the_workflow_with_request_changes(tmp_path):
    def use_note(app):
        app["instructions"][0]["prompt"] = "Read {{ workflow.note }}."
        step(app, "review").update(requestChanges="draft")
        app["workflows"].append(
            {
                "name": "file_note",
                "inputs": [{"name": "note", "type": "text"}],
                "steps": [{"name": "save", "run": "true"}],
            }
        )

    check_manifests([write_manifest(tmp_path, "lead-desk.yaml", use_note)])


def test_the_check_accepts_an_ask_that_names_a_file_and_the_file_of_a_linked_row(tmp_path):
    def ask_for_files(manifest):
        fields(manifest).extend(
            [{"name": "asset", "type": "file"}, {"name": "brand", "type": "Brand"}]
        )
        manifest["records"].append(
            {
                "name": "Brand",
                "fields": [
                    {"name": "name", "type": "slug", "key": True},
                    {"name": "logo", "type": "file"},
                ],
            }
        )
        step(manifest, "review").update(ask=["reply", "asset", "brand.logo"])

    check_manifests(write_installation(tmp_path, "lead-desk.yaml", ask_for_files))


def test_the_check_lets_a_box_hold_the_token_of_the_app_that_a_service_installed(tmp_path):
    class Pager(Service):
        host = "api.pager.example"

        class Authentication(auth.Authentication):
            oauth = auth.Oauth(
                authorization_endpoint="https://pager.example/oauth/authorize",
                token_endpoint="https://pager.example/oauth/token",
            )

    paths = write_installation(
        tmp_path,
        "wrangler-deploy-repo.yaml",
        lambda manifest: manifest.update(secrets=["pager.access_token"]),
    )

    check_manifests(paths)


def test_the_check_refuses_choices_for_a_service_with_granted_accounts(tmp_path):
    service_registry.register(importlib.import_module("druks.services.instagram").Instagram)
    paths = write_installation(
        tmp_path,
        "peer-tracker.yaml",
        lambda manifest: fields(manifest)[3].update(type="instagram", choices=["studio"]),
    )

    with pytest.raises(ManifestError, match="Remove 'choices'"):
        check_manifests(paths)


def test_the_check_refuses_a_sign_in_in_a_box_of_a_service_that_declares_no_host(tmp_path):
    class Outlook(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://login.example.com/authorize",
                token_endpoint="https://login.example.com/token",
                identity_endpoint="https://login.example.com/me",
                identity_key="email",
            )

    def sign_in_to_outlook(manifest):
        fields(manifest)[0].update(type="outlook")
        step(manifest, "sort").update(access=["outlook"])

    paths = write_installation(tmp_path, "mailbox.yaml", sign_in_to_outlook)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == (
        f"{tmp_path / 'mailbox.yaml'}: workflows.0.steps.0.access: The service "
        "'outlook' declares no host. A box sends a sign-in only to the host of its service. "
        "Name a service that declares a host."
    )


SIGN_IN_STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: label-my-mail
inputs:
  - {name: account, type: gmail}
access: [gmail.read]
run: "true"
"""


@pytest.mark.parametrize("kept_services", [[], ["github"]])
def test_the_check_takes_services_on_a_step_that_the_agent_of_its_workflow_answers(
    tmp_path, kept_services
):
    def keep_services(manifest):
        manifest["workflows"][0].update(agent="release-manager")
        step(manifest, "compare").update(services=kept_services)

    check_manifests(write_installation(tmp_path, "peer-tracker.yaml", keep_services))


def test_the_check_refuses_skills_on_a_step_file_that_a_workflow_with_an_agent_uses(tmp_path):
    paths = write_installation(
        tmp_path,
        "peer-tracker.yaml",
        lambda manifest: manifest["workflows"][0].update(agent="release-manager"),
    )
    write_manifest(
        tmp_path, "wrangler-deploy-repo.yaml", lambda manifest: manifest.update(skills=["deploys"])
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value).startswith(
        f"{tmp_path / 'peer-tracker.yaml'}: workflows.0.steps.3.uses: The workflow has the "
        "agent 'release-manager', and the Step file 'wrangler-deploy-repo' has 'skills'."
    )


@pytest.mark.parametrize("source", ["repository", "sign_in", "both"])
def test_github_access_needs_a_name_and_adds_no_consent_scope(tmp_path, source):
    if source == "repository":
        name = "osv-scan-dependencies.yaml"
        manifest = yaml.safe_load(EXAMPLES[name])
        manifest["inputs"] = [{"name": "repo", "type": "repository"}]
        workflow = manifest
    else:
        name = "mailbox.yaml"
        manifest = yaml.safe_load(EXAMPLES[name])
        fields(manifest)[0].update(type="github")
        if source == "both":
            fields(manifest).append({"name": "repo", "type": "repository"})
        workflow = manifest["workflows"][0]
    workflow["steps"] = [
        {"name": "read", "run": "true", "access": ["github.read"]},
        {"name": "write", "run": "true", "access": ["github.write"]},
    ]
    path = tmp_path / name
    path.write_text(yaml.safe_dump(manifest))
    checked = check_manifests([path])[path]
    workflows = [checked] if source == "repository" else checked.workflows
    assert list_scopes(workflows, [], ManifestSet())["github"] == set()

    workflow["steps"][0]["access"] = ["github"]
    path.write_text(yaml.safe_dump(manifest))
    with pytest.raises(ManifestError, match="'github' alone names no access"):
        check_manifests([path])


def test_a_step_file_can_ask_for_the_github_token_of_its_callers_repository(tmp_path):
    step_file = tmp_path / "push-a-fix.yaml"
    step_file.write_text(
        """apiVersion: druks/v1
kind: Step
name: push-a-fix
access: [github.write]
run: git push origin HEAD
"""
    )
    check_manifests([step_file])
    caller = write_manifest(
        tmp_path,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(steps=[{"name": "push", "uses": "push-a-fix"}]),
    )
    with pytest.raises(ManifestError, match="needs the GitHub token of a repository"):
        check_manifests([step_file, caller])
    workflow = yaml.safe_load(caller.read_text())
    workflow["inputs"] = [{"name": "repo", "type": "repository"}]
    caller.write_text(yaml.safe_dump(workflow))
    check_manifests([step_file, caller])


def test_the_check_refuses_a_step_file_whose_sign_in_is_no_key_of_the_row(tmp_path):
    def rename_the_key(manifest):
        fields(manifest)[0].update(name="inbox")
        fields(manifest).append({"name": "account", "type": "text"})
        manifest["workflows"][0].update(steps=[{"name": "label", "uses": "label-my-mail"}])

    paths = write_installation(tmp_path, "mailbox.yaml", rename_the_key)
    (tmp_path / "label-my-mail.yaml").write_text(SIGN_IN_STEP_FILE)

    with pytest.raises(ManifestError) as refused:
        check_manifests([*paths, tmp_path / "label-my-mail.yaml"])

    assert str(refused.value) == (
        f"{tmp_path / 'mailbox.yaml'}: workflows.0.steps.0.uses: The Step file 'label-my-mail' "
        "gives its box the sign-in 'account', and the key of the record is no 'gmail' named "
        "'account'. A Step file gets only the sign-in that the key of the row holds. Use it "
        "in a workflow whose record has that key."
    )


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        ({"to_default_branch": True}, "The format has no key 'to_default_branch' here."),
        ({"when": "{{ event.repo "}, "Line 1 is not a template"),
        (
            {"when": "{{ event.repo | regex_search('[') is not none }}"},
            "Line 1: Druks cannot compile the pattern '[' (unterminated character set",
        ),
        ({"when": "{{ record.repo }}"}, "'record' names nothing."),
        ({"subject": "{{ workflow.repo }}"}, "'workflow' names nothing."),
        ({"lookup": {"Peer.repo": "{{ event.repo }}"}}, "The format has no key 'lookup' here."),
        ({"inputs": {"branch": "{{ workspace.path }}"}}, "'workspace' names nothing."),
        ({"inputs": {"branch": "{{ event.ref }}"}}, "has no field 'ref'."),
        ({"inputs": {"title": "{{ event.repo }}"}}, "has no input 'title'."),
        ({"inputs": {"notes": "{{ event.repo }}"}}, "reads 'notes' from the row"),
    ],
)
def test_the_check_refuses_an_event_that_cannot_start_the_workflow(tmp_path, run, reason):
    def change(manifest):
        push_with_branch(manifest, optional=True)
        manifest["workflows"][2]["inputs"].append({"name": "notes", "optional": True})
        listen_to(manifest, {"github.repo_pushed": run})

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert reason in str(refused.value)


def test_the_check_refuses_a_subject_without_a_record_on_an_event_of_no_sign_in(tmp_path):
    def change(manifest):
        manifest.update(runs={"onEvent": {"github.repo_pushed": {"subject": "{{ event.repo }}"}}})

    paths = write_installation(tmp_path, "osv-scan-dependencies.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert "'subject' needs a workflow with a record, or the event of a watcher" in str(
        refused.value
    )


def test_the_check_takes_a_value_of_an_instruction_that_reads_the_answer_of_its_agent(tmp_path):
    paths = write_installation(
        tmp_path, "peer-tracker.yaml", lambda manifest: answer_and_count(manifest, "notes")
    )

    check_manifests(paths)


@pytest.mark.parametrize(
    "value",
    [
        1,
        {"title": "app"},
        [],
        [{}],
        ["title"],
        [{"title": None}],
        [{"title": []}],
        [{"title": {"text": "a"}}],
    ],
)
def test_the_file_refuses_an_empty_map_or_list_and_a_value_of_the_wrong_form(tmp_path, value):
    path = write_manifest(
        tmp_path,
        "wrangler-deploy-repo.yaml",
        lambda manifest: manifest["outputs"][0].update(value=value),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value).startswith(f"{path}: outputs.0.value: The 'value' does not fit")


@pytest.mark.parametrize(
    ("output", "key", "reason"),
    [
        (
            {"name": "tags", "type": "text", "many": True, "value": [{"title": "app"}]},
            "",
            "'tags' does not list the rows of a record",
        ),
        (
            {"name": "product", "value": [{"name": "app"}]},
            "",
            "'product' does not list the rows of a record",
        ),
        (
            {"name": "features", "value": [{"title": "app"}, {"titel": "web"}]},
            ".1.titel",
            "The record 'Feature' has no field 'titel'. Name a field of 'Feature'.",
        ),
        (
            {"name": "features", "value": [{"title": "app", "notes": "{{ workflow.breif }}"}]},
            ".0.notes",
            "'workflow.breif' names a value",
        ),
    ],
)
def test_the_check_refuses_a_map_that_does_not_fit_the_output(tmp_path, output, key, reason):
    def change(manifest):
        list_features(manifest, key=True, answer=False)
        step(manifest, "tabulate")["outputs"] = [output]

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    [refusal] = str(refused.value).splitlines()
    assert f"workflows.0.steps.1.outputs.0.value{key}: " in refusal
    assert reason in refusal


def test_a_map_of_an_instruction_reads_the_answer_of_its_agent(tmp_path):
    def change(manifest):
        list_features(manifest, key=True, answer=False)
        manifest["instructions"][0]["outputs"] = [
            {"name": "notes", "type": "text"},
            {"name": "features", "value": [{"title": "{{ workflow.notes }}"}]},
        ]

    check_manifests(write_installation(tmp_path, "peer-tracker.yaml", change))


def listen(manifest, starts):
    """Give the app one workflow for each name of ``starts``, on the record and with
    the ``runs`` that the name maps to. A workflow with no record takes none. Product
    links to Peer, so a workflow on Product can listen to Peer."""
    manifest["records"][1]["fields"].append({"name": "lead", "type": "Peer"})
    manifest["workflows"] = [
        {"name": name, "record": record, "runs": how, "steps": [{"name": "work", "run": "true"}]}
        for name, (record, how) in starts.items()
    ]


@pytest.mark.parametrize("change", ["Peer", "Peer.profile"])
def test_the_check_refuses_workflows_that_start_each_other(tmp_path, change):
    starts = {
        "first": ("Peer", {"onWorkflowFinished": ["third"]}),
        "second": ("Peer", {"onRecordChange": [change]}),
        "third": ("Peer", {"onWorkflowFinished": ["second"]}),
    }
    paths = write_installation(
        tmp_path, "peer-tracker.yaml", lambda manifest: listen(manifest, starts)
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == (
        f"{tmp_path / 'peer-tracker.yaml'}: workflows.0.runs: These workflows start each "
        "other with no end: 'peer_tracker.first' starts 'peer_tracker.second', "
        "'peer_tracker.second' starts 'peer_tracker.third', 'peer_tracker.third' starts "
        "'peer_tracker.first'. Remove one of these starts from 'onRecordChange' "
        "or 'onWorkflowFinished', or one of the 'uses' steps that call a Workflow file."
    )


def test_the_check_refuses_a_circle_through_a_listed_record(tmp_path):
    path = tmp_path / "list-items.yaml"
    path.write_text("""
apiVersion: druks/v1
kind: App
name: list_items
records:
  - name: Owner
    fields:
      - {name: name, type: text, key: true}
      - {name: items, type: Item, many: true}
      - {name: lead, type: Item}
  - name: Item
    fields:
      - {name: code, type: text, key: true}
workflows:
  - name: first
    record: Owner
    runs: {onRecordChange: [Item]}
    steps: [{name: work, run: "true"}]
  - name: second
    record: Item
    runs: {onRecordChange: [Item]}
    steps: [{name: work, run: "true"}]
""")

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.0.runs: These workflows start each other with no end: "
        "'list_items.first' starts 'list_items.second', 'list_items.second' starts "
        "'list_items.first'. Remove one of these starts from 'onRecordChange' "
        "or 'onWorkflowFinished', or one of the 'uses' steps that call a Workflow file."
    )


def listen_and_require(manifest, starts):
    """Give the app the workflows of ``starts``, as ``listen`` does, and give the first
    one the required input ``score``, which is no field of a record."""
    listen(manifest, starts)
    manifest["workflows"][0]["inputs"] = [{"name": "score", "type": "number"}]


@pytest.mark.parametrize(
    ("change", "key", "reason"),
    [
        (
            lambda manifest: listen(
                manifest,
                {
                    "compare": ("Peer", {"onWorkflowFinished": ["score"]}),
                    "score": ("Product", {"onDemand": True}),
                },
            ),
            "workflows.0.runs.onWorkflowFinished",
            "The workflow 'compare' works on 'Peer' and runs after 'score', which works on "
            "'Product'. Druks cannot tell which 'Peer' the new run works on. Name a workflow "
            "on 'Peer', or remove the record of 'compare'.",
        ),
        (
            lambda manifest: listen_and_require(
                manifest,
                {
                    "compare": ("Peer", {"onWorkflowFinished": ["score"]}),
                    "score": ("Peer", {"onDemand": True}),
                },
            ),
            "workflows.0.inputs.0",
            "The workflow 'compare' runs 'onWorkflowFinished' and requires the input "
            "'score', which is no field of 'Peer'. A finished run can leave any value empty. "
            "Make the input optional, and name it in 'needs' when the workflow cannot run "
            "without it.",
        ),
    ],
)
def test_the_check_refuses_a_workflow_that_a_finished_run_cannot_start(
    tmp_path, change, key, reason
):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == f"{tmp_path / 'peer-tracker.yaml'}: {key}: {reason}"


def test_the_check_accepts_two_workflows_that_listen_to_their_own_record(tmp_path):
    starts = {
        "watch_peer": ("Peer", {"onRecordChange": ["Peer"]}),
        "watch_product": ("Product", {"onRecordChange": ["Product", "Peer"]}),
    }

    check_manifests(
        write_installation(tmp_path, "peer-tracker.yaml", lambda manifest: listen(manifest, starts))
    )


def test_the_check_refuses_workflow_files_that_start_each_other_across_the_installation(
    tmp_path,
):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_manifest(
        installation,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest["runs"].update(onWorkflowFinished=["osv-report-findings"]),
    )
    given = write_manifest(
        tmp_path,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(
            name="osv-report-findings", runs={"onWorkflowFinished": ["osv-scan-dependencies"]}
        ),
    )
    given = given.rename(tmp_path / "osv-report-findings.yaml")

    with pytest.raises(ManifestError) as refused:
        check_manifests([given], installation=installation)

    (refusal,) = str(refused.value).splitlines()
    assert (
        "'osv-scan-dependencies' starts 'osv-report-findings', "
        "'osv-report-findings' starts 'osv-scan-dependencies'"
    ) in refusal


def test_the_check_refuses_a_workflow_file_that_calls_the_workflow_that_starts_it(tmp_path):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_manifest(
        installation,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(name="osv-report-findings"),
    ).rename(installation / "osv-report-findings.yaml")
    given = write_manifest(
        tmp_path,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(
            runs={"onWorkflowFinished": ["osv-report-findings"]},
            steps=[{"name": "report", "uses": "osv-report-findings"}],
        ),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([given], installation=installation)

    refusal = str(refused.value)
    assert "'osv-scan-dependencies' starts 'osv-report-findings'" in refusal
    assert "'osv-report-findings' starts 'osv-scan-dependencies'" in refusal


def test_the_check_refuses_a_for_each_that_names_no_input_of_the_workflow_file(tmp_path):
    paths = write_installation(
        tmp_path,
        "peer-tracker.yaml",
        lambda manifest: manifest["workflows"][0]["steps"].append(
            {
                "name": "scan",
                "uses": "osv-scan-dependencies",
                "forEach": {"lockfile": "{{ ['uv.lock'] }}"},
            }
        ),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert (
        "workflows.0.steps.5.forEach: The Workflow file 'osv-scan-dependencies' has no "
        "input 'lockfile'. Name one of its inputs."
    ) in str(refused.value)


FOR_EACH_READERS = {
    "review-a-change.yaml": """
apiVersion: druks/v1
kind: Workflow
name: review-a-change
inputs:
  - {name: reviewer, type: text}
outputs:
  - {name: verdict, optional: true}
  - {name: notes}
  - {name: rows, optional: true}
  - {name: sources}
  - {name: tags, optional: true}
steps:
  - name: assess
    run: assess
    outputs:
      - {name: verdict, type: text, optional: true}
      - {name: notes, type: text}
      - {name: rows, optional: true, fields: [{name: title, type: text}]}
      - {name: sources, type: text, many: true}
      - {name: tags, type: text, many: true, optional: true}
""",
    "take-the-verdicts.yaml": """
apiVersion: druks/v1
kind: Step
name: take-the-verdicts
inputs:
  - {name: verdict, type: text, many: true}
  - {name: tags, type: text, many: true, optional: true}
run: "true"
""",
    "take-the-tags.yaml": """
apiVersion: druks/v1
kind: Step
name: take-the-tags
inputs:
  - {name: tags, type: text, many: true, optional: true}
run: "true"
""",
    "review-all-changes.yaml": """
apiVersion: druks/v1
kind: Workflow
name: review-all-changes
inputs:
  - {name: reviewers, type: text, many: true}
outputs:
  - {name: verdict}
  - {name: notes}
  - {name: tags, type: text, many: true}
  - {name: sources}
steps:
  - {name: early, uses: take-the-tags}
  - name: review
    uses: review-a-change
    forEach:
      reviewer: "{{ workflow.reviewers }}"
  - {name: take, uses: take-the-verdicts}
  - {name: show, ask: [rows]}
  - {name: question, ask: [verdict]}
  - {name: list, ask: [sources]}
  - {name: label, ask: [tags]}
""",
    "reviews.yaml": """
apiVersion: druks/v1
kind: App
name: reviews
records:
  - name: Change
    fields:
      - {name: title, type: text, key: true}
      - {name: reviewers, type: text, many: true}
      - {name: verdict, type: text, many: true, editable: true}
      - {name: notes, type: text, many: true, editable: true}
workflows:
  - name: review_change
    record: Change
    steps:
      - name: review
        uses: review-a-change
        forEach:
          reviewer: "{{ record.reviewers }}"
""",
}


def test_the_check_refuses_each_reader_of_a_for_each_list_that_takes_no_empty_item(tmp_path):
    """A called workflow that gave no value for an optional output has a null at its
    place in the list. The questions of an 'ask' step leave it out, and each other
    reader of a list is refused. The step joins the lists of a 'many' output into one
    list with no null, so each reader takes 'tags' and 'sources'. The step 'early' reads
    before the forEach step, so it is no reader."""
    paths = []
    for name, text in FOR_EACH_READERS.items():
        paths.append(tmp_path / name)
        paths[-1].write_text(text)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    cause = "can hold an empty item, because 'review' has 'forEach' and 'review-a-change'"
    refusals = [line.removeprefix(f"{tmp_path}/") for line in str(refused.value).splitlines()]
    assert [refusal.partition(" does not always give it. ")[0] for refusal in refusals] == [
        f"review-all-changes.yaml: steps.2.uses: 'verdict' {cause}",
        f"review-all-changes.yaml: steps.3.ask: 'rows' {cause}",
        f"review-all-changes.yaml: outputs.0: 'verdict' {cause}",
        f"reviews.yaml: workflows.0.steps.0: 'verdict' {cause}",
    ]
    assert "The edit form of the field 'verdict' takes no empty item." in refusals[-1]


def test_a_list_that_a_later_step_gives_reaches_an_ask_step_after_request_changes(tmp_path):
    called = tmp_path / "review-a-change.yaml"
    called.write_text(FOR_EACH_READERS["review-a-change.yaml"])
    path = tmp_path / "review-all-changes.yaml"
    path.write_text("""
apiVersion: druks/v1
kind: Workflow
name: review-all-changes
inputs:
  - {name: reviewers, type: text, many: true}
  - {name: rows, many: true, fields: [{name: title, type: text}]}
steps:
  - {name: read, run: "true"}
  - {name: show, ask: [rows], requestChanges: read}
  - {name: review, uses: review-a-change, forEach: {reviewer: "{{ workflow.reviewers }}"}}
""")

    with pytest.raises(ManifestError) as refused:
        check_manifests([called, path])

    assert str(refused.value) == (
        f"{path}: steps.1.ask: 'rows' can hold an empty item, because 'review' has 'forEach' and "
        "'review-a-change' does not always give it. The table of an 'ask' step takes no empty "
        "item. Remove 'optional' from the output 'rows' of the Workflow file 'review-a-change'."
    )


TWO_KINDS = {
    "a-step.yaml": """
apiVersion: druks/v1
kind: Step
name: two-kinds
outputs: [{name: STEP_OUTPUT, type: text}]
run: "true"
""",
    "a-workflow.yaml": """
apiVersion: druks/v1
kind: Workflow
name: two-kinds
inputs: [{name: item, type: text}]
outputs: [{name: WORKFLOW_OUTPUT}]
steps:
  - {name: work, run: "true", outputs: [{name: WORKFLOW_OUTPUT, type: text}]}
""",
    "boards.yaml": """
apiVersion: druks/v1
kind: App
name: boards
records:
  - name: Board
    fields:
      - {name: title, type: text, key: true}
      - {name: items, type: text, many: true}
      - {name: rows, type: Row, many: true}
  - name: Row
    fields: [{name: title, type: text}]
workflows:
  - name: fill
    record: Board
    steps:
      - {name: each, uses: two-kinds, forEach: {item: "{{ record.items }}"}}
      - {name: review, ask: [title], requestChanges: each}
""",
}


@pytest.mark.parametrize(
    ("step_output", "workflow_output", "keys"),
    [
        ("rows", "other", []),
        # The called Workflow file still types what a forEach step writes to a field.
        ("other", "rows", ["workflows.0.steps.0", "records.0.fields.2"]),
        ("note", "other", ["workflows.0.steps.0", "records.0.fields.2"]),
        ("other", "note", ["records.0.fields.2"]),
    ],
)
def test_a_for_each_step_on_a_name_of_two_files_gives_the_outputs_of_the_step_file(
    tmp_path, step_output, workflow_output, keys
):
    """Nothing writes the list 'rows', the field 2, when the Step file does not give it. The
    step cannot give 'note' in a workflow with 'requestChanges'."""
    paths = []
    for name, text in TWO_KINDS.items():
        text = text.replace("STEP_OUTPUT", step_output).replace("WORKFLOW_OUTPUT", workflow_output)
        paths.append(tmp_path / name)
        paths[-1].write_text(text)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    found = [refusal.key for refusal in refused.value.refusals]
    # The second file of the name and 'forEach' on a Step file take a refusal in each case.
    assert sorted(found) == sorted(["name", "workflows.0.steps.0.forEach", *keys])


def test_the_check_refuses_a_call_of_a_workflow_file_when_nothing_gives_a_required_input(
    tmp_path,
):
    paths = write_installation(
        tmp_path,
        "peer-tracker.yaml",
        lambda manifest: manifest["workflows"][0]["steps"].append(
            {"name": "scan", "uses": "osv-scan-dependencies"}
        ),
    )
    write_manifest(
        tmp_path,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(inputs=[{"name": "lockfile", "type": "text"}]),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == (
        f"{tmp_path / 'peer-tracker.yaml'}: workflows.0.steps.5.uses: The Workflow file "
        "'osv-scan-dependencies' needs the input 'lockfile', and no input, field or earlier "
        "output has that name. Give the workflow an input, a field of its record or an "
        "output of an earlier step with the name 'lockfile'."
    )


def list_features(manifest, key=False, answer=True):
    """Give Peer a ``many`` field that lists the record Feature. ``key`` gives Feature
    a key, and ``answer`` gives a step of the workflow on Peer an output for the field."""
    fields(manifest).append({"name": "features", "type": "Feature", "many": True})
    manifest["records"].append(
        {
            "name": "Feature",
            "fields": [
                {"name": "title", "type": "text", "key": key},
                {"name": "notes", "type": "text"},
            ],
        }
    )
    if answer:
        step(manifest, "tabulate")["outputs"] = [{"name": "features"}]


def add_features_by_hand(manifest):
    list_features(manifest)
    manifest["workflows"].append(
        {"name": "note_feature", "record": "Feature", "steps": [{"name": "note", "run": "true"}]}
    )


def edit_a_feature(manifest):
    list_features(manifest)
    manifest["records"][2]["fields"][1].update(editable=True)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            add_features_by_hand,
            "The record 'Feature' has no key, so an answer named 'features' replaces all "
            "its rows. A workflow works on 'Feature', so a person adds rows that the "
            "answer deletes. Give 'Feature' a field with 'key: true'.",
        ),
        (
            edit_a_feature,
            "The record 'Feature' has no key, so an answer named 'features' replaces all "
            "its rows. A person edits the field 'notes', and the answer deletes the edit. "
            "Give 'Feature' a field with 'key: true'.",
        ),
        (
            lambda manifest: list_features(manifest, answer=False),
            "Nothing writes the record 'Feature'. No workflow works on it, and no step of "
            "a workflow on 'Peer' gives an output named 'features'. Add that output to a "
            "step, or remove the field.",
        ),
    ],
)
def test_the_check_refuses_a_many_field_that_loses_rows(tmp_path, change, reason):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == f"{tmp_path / 'peer-tracker.yaml'}: records.0.fields.5: {reason}"


def keep_the_rows_by_key(manifest):
    list_features(manifest, key=True)
    manifest["workflows"].append(
        {"name": "note_feature", "record": "Feature", "steps": [{"name": "note", "run": "true"}]}
    )
    fields(manifest).append({"name": "best", "type": "Feature"})
    manifest["records"][2]["fields"][1].update(editable=True)


def add_features_only_by_hand(manifest):
    list_features(manifest, answer=False)
    manifest["workflows"].append(
        {"name": "note_feature", "record": "Feature", "steps": [{"name": "note", "run": "true"}]}
    )


@pytest.mark.parametrize("change", [keep_the_rows_by_key, add_features_only_by_hand])
def test_the_check_accepts_a_many_field_that_loses_no_rows(tmp_path, change):
    check_manifests(write_installation(tmp_path, "peer-tracker.yaml", change))


@pytest.mark.parametrize(
    ("has_key", "removal", "key", "reason"),
    [
        (
            True,
            {"remove": "missing", "where": "{{ true }}"},
            ".remove",
            "'missing' names no 'many' field of 'Peer'",
        ),
        (
            True,
            {"remove": "product", "where": "{{ true }}"},
            ".remove",
            "'product' names no 'many' field of 'Peer'",
        ),
        (
            True,
            {"remove": "tags", "where": "{{ true }}"},
            ".remove",
            "'tags' names no 'many' field of 'Peer' that lists a record",
        ),
        (
            False,
            {"remove": "features", "where": "{{ true }}"},
            ".remove",
            "The record 'Feature' has no key",
        ),
        (True, {"remove": "features"}, "", "The step has 'remove' and no 'where'."),
        (True, {"where": "{{ true }}"}, "", "The step has 'where' and no 'remove'."),
        (
            True,
            {"remove": "features", "where": "{{ true }}", "outputs": [{"name": "notes"}]},
            "",
            "The step has 'remove' and 'outputs'.",
        ),
        (
            True,
            {"remove": "features", "where": "{{ true }}", "run": "true"},
            "",
            "The step has 'run' and 'remove'.",
        ),
        (
            True,
            {"remove": "features", "where": "{{ row.repo }}"},
            ".where",
            "The record 'Feature' has no field 'repo'.",
        ),
        (
            True,
            {"remove": "features", "where": "{{ workflow.missing }}"},
            ".where",
            "'workflow.missing' names a value",
        ),
        (
            True,
            {"remove": "features", "where": "{{ true }}", "when": "{{ row.title }}"},
            ".when",
            "'row' names nothing.",
        ),
    ],
)
def test_the_check_refuses_a_step_that_cannot_remove_rows(tmp_path, has_key, removal, key, reason):
    def change(manifest):
        list_features(manifest, key=has_key)
        fields(manifest).append({"name": "tags", "type": "text", "many": True})
        manifest["workflows"][0]["steps"].append({"name": "drop", **removal})

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert f"workflows.0.steps.5{key}: {reason}" in str(refused.value)


def test_the_check_refuses_remove_in_a_workflow_with_no_record(tmp_path):
    drop = {"name": "drop", "remove": "features", "where": "{{ true }}"}
    path = write_manifest(
        tmp_path,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(steps=[drop]),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: steps.0.remove: The workflow 'osv-scan-dependencies' has no "
        "record. Use 'remove' in a workflow with a record."
    )


def test_the_check_refuses_announce_in_a_workflow_with_no_record(tmp_path):
    sweep = {"name": "sweep", "steps": [{"name": "read", "run": "true", "announce": "Swept."}]}
    path = write_manifest(
        tmp_path, "lead-desk.yaml", lambda manifest: manifest["workflows"].append(sweep)
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == (
        f"{path}: workflows.1.steps.0.announce: The workflow 'sweep' has no record, so no "
        "row shows the sentence. Use 'announce' in a workflow with a record."
    )


def add_inboxes(manifest):
    """Give the app the record ``Inbox``, whose key is a sign-in to Gmail."""
    manifest["records"].append(
        {"name": "Inbox", "fields": [{"name": "account", "type": "gmail", "key": True}]}
    )


def save_mails(manifest, *, event="cloudflare.deployed", key_name="sender", **key):
    """Give the app the record ``Mail``, which the event ``event`` saves by its key
    ``key_name``, with the parts ``key`` of the key field."""
    manifest["records"].append(
        {
            "name": "Mail",
            "fields": [
                {"name": key_name, "type": "text", "key": True, **key},
                {"name": "subject", "type": "text"},
            ],
            "saves": {"onEvent": {event: {}}},
        }
    )


def triage_mails(manifest):
    """``triage_mail`` runs ``onRecordAdd`` on ``Mail``, with the input ``urgency``, which
    no field and no field of the event has."""
    save_mails(manifest)
    manifest["workflows"].append(
        {
            "name": "triage_mail",
            "record": "Mail",
            "runs": {"onRecordAdd": True},
            "inputs": [{"name": "urgency", "type": "text"}],
            "steps": [{"name": "triage", "run": "true"}],
        }
    )


@pytest.mark.parametrize(
    ("change", "key", "reason"),
    [
        (
            lambda manifest: save_mails(manifest, key=False),
            "records.2.saves",
            "The record 'Mail' has 'saves' and no key.",
        ),
        (
            lambda manifest: save_mails(manifest, key_name="mail_id"),
            "records.2.saves.onEvent.cloudflare.deployed",
            "The event 'cloudflare.deployed' has no field with the name of the key of the "
            "record 'Mail', so it finds no row to save.",
        ),
        (
            lambda manifest: save_mails(manifest, editable=True),
            "records.2.saves",
            "The record 'Mail' has 'saves', and a person edits its key 'sender'.",
        ),
        (
            lambda manifest: (
                save_mails(manifest),
                fields(manifest).append({"name": "mails", "type": "Mail", "many": True}),
            ),
            "records.2.saves",
            "The record 'Mail' has 'saves' without 'in'. Use 'in: Peer.mails'",
        ),
        (
            lambda manifest: (
                save_mails(manifest),
                fields(manifest).append({"name": "mails", "type": "Mail", "many": True}),
                manifest["records"][2]["saves"].update({"in": "Peer.notes"}),
            ),
            "records.2.saves.in",
            "'Peer.notes' does not list 'Mail'.",
        ),
        (
            lambda manifest: (
                save_mails(manifest),
                manifest["records"][2]["saves"].update({"in": "Peer.mails"}),
            ),
            "records.2.saves.in",
            "No 'many' field lists 'Mail'. Remove 'in'.",
        ),
        (
            lambda manifest: (
                save_mails(manifest),
                manifest["records"][2]["saves"]["onEvent"]["cloudflare.deployed"].update(
                    fields={"title": "{{ event.subject }}"}
                ),
            ),
            "records.2.saves.onEvent.cloudflare.deployed.fields",
            "The record 'Mail' has no field 'title'.",
        ),
        (
            lambda manifest: (
                save_mails(manifest),
                manifest["records"][2]["fields"].append(
                    {"name": "approval", "type": "approval", "of": ["subject"]}
                ),
                manifest["records"][2]["saves"]["onEvent"]["cloudflare.deployed"].update(
                    fields={"approval": "{{ event.subject }}"}
                ),
            ),
            "records.2.saves.onEvent.cloudflare.deployed.fields.approval",
            "An event cannot write the approval 'approval'.",
        ),
        (
            lambda manifest: save_mails(manifest, type="gmail"),
            "records.2.saves",
            "The record 'Mail' has 'saves', and its rows hold a sign-in.",
        ),
        (
            lambda manifest: save_mails(manifest, event="gmail.email_received"),
            "records.2.saves.onEvent.gmail.email_received",
            "The record 'Mail' has 'saves' on 'gmail.email_received', the event of the watcher "
            "'gmail-watch-inbox' on each sign-in to 'gmail', and no field typed 'user'.",
        ),
        (
            lambda manifest: (
                save_mails(manifest, event="gmail.email_received"),
                manifest["records"][2]["fields"].extend(
                    [{"name": "host", "type": "user"}, {"name": "guest", "type": "user"}]
                ),
            ),
            "records.2.saves.onEvent.gmail.email_received",
            "The record 'Mail' has 'saves' on 'gmail.email_received', the event of the watcher "
            "'gmail-watch-inbox' on each sign-in to 'gmail', and 2 fields typed 'user': host, "
            "guest.",
        ),
        (
            triage_mails,
            "workflows.3.inputs.0",
            "The workflow 'triage_mail' runs 'onRecordAdd' on 'Mail', which the event "
            "'cloudflare.deployed' saves, and requires the input 'urgency'",
        ),
        (
            lambda manifest: (
                triage_mails(manifest),
                manifest["workflows"][3].update(
                    inputs=[{"name": "peers", "type": "Peer", "many": True}]
                ),
            ),
            "workflows.3.inputs.0",
            "The workflow 'triage_mail' runs 'onRecordAdd' and requires the input 'peers', "
            "which holds rows of 'Peer'.",
        ),
    ],
)
def test_the_check_refuses_a_record_that_no_event_can_save_or_an_add_it_cannot_start(
    tmp_path, change, key, reason
):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value).startswith(f"{tmp_path / 'peer-tracker.yaml'}: {key}: {reason}")
    assert len(str(refused.value).splitlines()) == 1


def test_an_event_input_does_not_fill_the_input_of_a_run_on_record_add(tmp_path):
    def change(manifest):
        triage_mails(manifest)
        manifest["workflows"][-1]["runs"]["onEvent"] = {
            "cloudflare.deployed": {"inputs": {"urgency": "{{ event.subject }}"}}
        }

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    [line] = str(refused.value).splitlines()
    assert "runs 'onRecordAdd' on 'Mail'" in line and "requires the input 'urgency'" in line


@pytest.mark.parametrize(
    ("save", "reason"),
    [
        ({"owner": "sender"}, "The format has no key 'owner' here."),
        ({"when": "{{ event.sender "}, "Line 1 is not a template"),
        ({"when": "{{ record.subject }}"}, "'record' names nothing."),
        ({"fields": {"subject": "{{ workflow.title }}"}}, "'workflow' names nothing."),
        ({"when": "{% include 'mail' %}"}, "Line 1 reads another template."),
        (
            {"fields": {"subject": "{{ event.contact.name }}"}},
            "The event 'cloudflare.deployed' has no field 'contact'. "
            "Its fields are: sender, subject.",
        ),
        (
            {"lookup": {"Peer.repo": "{{ event.sender }}"}},
            "'lookup' needs 'saves.in'.",
        ),
    ],
)
def test_the_check_refuses_a_save_that_cannot_read_the_event(tmp_path, save, reason):
    def change(manifest):
        save_mails(manifest)
        manifest["records"][2]["saves"]["onEvent"]["cloudflare.deployed"] = save

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert reason in str(refused.value)


@pytest.mark.parametrize(
    "field",
    [
        {"name": "reader", "type": "user"},
        {"name": "letter", "type": "file"},
        {"name": "products", "type": "Product", "many": True},
    ],
)
def test_the_check_refuses_a_line_for_a_field_that_takes_nothing_from_an_event(tmp_path, field):
    def change(manifest):
        save_mails(manifest)
        mail = manifest["records"][2]
        mail["fields"].append(field)
        mail["saves"]["onEvent"]["cloudflare.deployed"]["fields"] = {
            field["name"]: "{{ event.subject }}"
        }

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert f"An event cannot write the field '{field['name']}'" in str(refused.value)


def test_the_check_refuses_a_line_for_a_counted_field(tmp_path):
    def change(manifest):
        save_mails(manifest)
        mail = manifest["records"][2]
        mail["fields"].append({"name": "mails", "type": "number", "count": "Mail"})
        mail["saves"]["onEvent"]["cloudflare.deployed"]["fields"] = {"mails": "{{ event.subject }}"}

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert "Druks counts 'mails' only on a page." in str(refused.value)
    assert "An event cannot write the field 'mails'" not in str(refused.value)


@pytest.mark.parametrize(
    ("save", "reason"),
    [
        ({}, "The event 'cloudflare.deployed' has no field 'repo'. Use 'lookup'"),
        ({"lookup": {}}, "Give exactly one entry in 'lookup'."),
        (
            {"lookup": {"Peer.repo": "{{ event.sender }}", "Peer.notes": "{{ event.subject }}"}},
            "Give exactly one entry in 'lookup'.",
        ),
        (
            {"lookup": {"repo": "{{ event.sender }}"}},
            "'lookup' names 'repo', and that is no field of 'Peer'. Name a field as "
            "'Peer.<field>', such as 'Peer.repo'.",
        ),
        (
            {"lookup": {"Peer.nothing": "{{ event.sender }}"}},
            "'lookup' names 'Peer.nothing', and that is no field of 'Peer'.",
        ),
        (
            {"lookup": {"Peer.profile": "{{ event.sender }}"}},
            "'lookup' names 'Peer.profile', and 'profile' is no key and no 'text' field "
            "without 'many'. Druks finds the owner row by one of them. Use 'Peer.repo' or "
            "such a field in 'lookup'.",
        ),
        (
            {"lookup": {"Peer.tags": "{{ event.sender }}"}},
            "'lookup' names 'Peer.tags', and 'tags' is no key and no 'text' field without 'many'.",
        ),
        ({"lookup": {"Peer.repo": "{{ workspace.repo }}"}}, "'workspace' names nothing."),
        (
            {"lookup": {"Peer.repo": "{{ event['repository'] }}"}},
            "The event 'cloudflare.deployed' has no field 'repository'.",
        ),
    ],
)
def test_the_check_refuses_a_save_that_cannot_find_the_owner_row(tmp_path, save, reason):
    def change(manifest):
        save_mails(manifest)
        fields(manifest).append({"name": "mails", "type": "Mail", "many": True})
        fields(manifest).append({"name": "tags", "type": "text", "many": True})
        saves = manifest["records"][2]["saves"]
        saves["in"] = "Peer.mails"
        saves["onEvent"]["cloudflare.deployed"] = save

    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert reason in str(refused.value)


def test_the_check_accepts_a_lookup_by_a_field_with_choices_and_no_type(tmp_path):
    def change(manifest):
        save_mails(manifest)
        choose_the_stage_of_a_peer(manifest)
        fields(manifest).append({"name": "mails", "type": "Mail", "many": True})
        saves = manifest["records"][2]["saves"]
        saves["in"] = "Peer.mails"
        saves["onEvent"]["cloudflare.deployed"] = {"lookup": {"Peer.stage": "{{ event.subject }}"}}

    check_manifests(write_installation(tmp_path, "peer-tracker.yaml", change))


def choose_the_stage_of_a_peer(manifest):
    fields(manifest).append({"name": "stage", "choices": ["new", "watched"]})


def give_an_input_an_optional_part(manifest):
    manifest["workflows"][1]["inputs"].append(
        {
            "name": "plan",
            "optional": True,
            "fields": [
                {"name": "goal", "type": "text"},
                {"name": "deadline", "type": "time", "optional": True},
            ],
        }
    )


def read_the_answers_in_a_prompt_that_two_steps_use(manifest):
    manifest["instructions"][0]["prompt"] += (
        "{% if workflow.answers %}{{ workflow.answers }}{% endif %}"
    )
    manifest["workflows"][0]["steps"].insert(3, {"name": "compare_again", "instruction": "compare"})


def name_an_input_subject(manifest):
    manifest["workflows"][1]["inputs"].append({"name": "subject", "type": "text", "optional": True})


def name_an_instruction_discover(manifest):
    manifest["instructions"][0]["name"] = "discover"
    step(manifest, "compare")["instruction"] = "discover"


VERDICTS = {
    "name": "verdicts",
    "many": True,
    "fields": [{"name": "feature", "type": "slug"}, {"name": "note", "type": "text"}],
}


def give_an_instruction_an_output_of_rows(manifest):
    manifest["instructions"][0]["outputs"] = [VERDICTS]


def give_an_unused_instruction_an_output_of_rows(manifest):
    manifest["instructions"].append({"name": "judge", "prompt": "Judge.", "outputs": [VERDICTS]})


def give_a_step_an_output_of_rows(manifest):
    step(manifest, "tabulate")["outputs"] = [VERDICTS]


def follow_skills_with_no_prompt(manifest):
    manifest["instructions"][0] = {"name": "compare", "skills": ["pricing-research"]}


def name_an_agent_that_the_check_does_not_look_for(manifest):
    manifest["workflows"][0]["agent"] = "release-manager"


def read_a_loop_value_in_a_prompt(manifest):
    manifest["instructions"][0]["prompt"] = (
        "{% for word in workflow.brief.split() %}{{ word.upper() }}{% endfor %}{{ workspace.path }}"
    )


def give_a_time_input_a_default(manifest):
    inputs(manifest).append({"name": "due", "optional": True, "default": "2026-12-02T10:00:00Z"})


def give_an_input_an_empty_default(manifest):
    inputs(manifest).append({"name": "note", "type": "text", "optional": True, "default": None})


def check_each_product_at_nine(manifest):
    """A tick fills a need on a fact, on a field, and on an input named like a field."""
    schedule(manifest, "Product", needs=["since", "profile"], inputs=[{"name": "profile"}])


def drive_a_browser(manifest):
    manifest["instructions"][0]["browser"] = {"readOnly": True}


def check_each_inbox_at_nine(manifest):
    """A tick starts a row with a sign-in as its owner."""
    add_inboxes(manifest)
    schedule(manifest, "Inbox")


@pytest.mark.parametrize(
    "change",
    [
        follow_skills_with_no_prompt,
        name_an_agent_that_the_check_does_not_look_for,
        read_a_loop_value_in_a_prompt,
        choose_the_stage_of_a_peer,
        give_an_instruction_an_output_of_rows,
        give_an_unused_instruction_an_output_of_rows,
        give_a_step_an_output_of_rows,
        name_an_input_subject,
        name_an_instruction_discover,
        give_an_input_an_optional_part,
        read_the_answers_in_a_prompt_that_two_steps_use,
        give_a_time_input_a_default,
        give_an_input_an_empty_default,
        list_features,
        check_each_product_at_nine,
        check_each_inbox_at_nine,
        drive_a_browser,
    ],
)
def test_the_check_accepts_each_shape_of_the_format(tmp_path, change):
    check_manifests(write_installation(tmp_path, "peer-tracker.yaml", change))


@pytest.mark.parametrize(
    ("name", "change"),
    [
        (
            "peer-tracker.yaml",
            lambda manifest: schedule(manifest, runs={"onSchedule": "0 9 * * *", "overlap": False}),
        ),
        ("osv-scan-dependencies.yaml", lambda manifest: manifest["runs"].update(overlap=True)),
    ],
)
def test_the_check_accepts_overlap_on_a_workflow_with_no_record_and_no_sign_in(
    tmp_path, name, change
):
    check_manifests(write_installation(tmp_path, name, change))


def take_mail(manifest, **parts):
    """``mailbox`` gets the workflow ``read_mail``, which has no record and takes the event
    of the watcher on gmail. ``parts`` replace parts of it."""
    manifest["workflows"].append(
        {
            "name": "read_mail",
            "inputs": [{"name": "account", "type": "gmail"}],
            "runs": {"onEvent": {"gmail.email_received": {}}},
            "steps": [{"name": "read", "run": "true", "access": ["gmail.read"]}],
        }
        | parts
    )


def test_the_check_accepts_a_workflow_with_no_record_that_takes_the_watcher_of_its_sign_in(
    tmp_path,
):
    check_manifests(write_installation(tmp_path, "mailbox.yaml", take_mail))


def read_each_email(manifest):
    """The Workflow file takes the event of the watcher on gmail."""
    manifest.update(
        inputs=[{"name": "account", "type": "gmail"}],
        runs={"onEvent": {"gmail.email_received": {}}},
    )
    manifest["steps"][0].update(access=["gmail.read"])


def test_the_check_accepts_a_workflow_file_that_takes_the_watcher_of_its_sign_in(tmp_path):
    check_manifests(write_installation(tmp_path, "osv-scan-dependencies.yaml", read_each_email))


@pytest.mark.parametrize(
    ("parts", "key", "reason"),
    [
        (
            {"runs": {"onWorkflowFinished": ["osv-scan-dependencies"]}},
            "runs.onWorkflowFinished",
            "The workflow 'osv-report-findings' runs after 'osv-scan-dependencies', and each "
            "run of 'osv-scan-dependencies' is on the sign-in of a person.",
        ),
        (
            {"steps": [{"name": "scan", "uses": "osv-scan-dependencies"}]},
            "steps.0.uses",
            "Each run of the Workflow file 'osv-scan-dependencies' is on the sign-in of a person",
        ),
    ],
)
def test_the_check_refuses_a_workflow_that_takes_what_a_run_on_a_sign_in_gives(
    tmp_path, parts, key, reason
):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_installation(installation, "osv-scan-dependencies.yaml", read_each_email)
    given = write_manifest(
        tmp_path,
        "osv-scan-dependencies.yaml",
        lambda manifest: manifest.update(name="osv-report-findings", **parts),
    ).rename(tmp_path / "osv-report-findings.yaml")

    with pytest.raises(ManifestError) as refused:
        check_manifests([given], installation=installation)

    assert f"{given}: {key}: {reason}" in str(refused.value)


@pytest.mark.parametrize(
    ("parts", "key", "reason"),
    [
        (
            {"inputs": [], "steps": [{"name": "read", "run": "true"}]},
            "workflows.1.runs.onEvent",
            "The workflow 'read_mail' runs 'onEvent' on gmail.email_received, of a watcher on "
            "each sign-in to gmail, and it has 0 inputs typed with such a service.",
        ),
        (
            {"runs": {"onDemand": True, "onEvent": {"gmail.email_received": {}}}},
            "workflows.1.runs",
            "The workflow 'read_mail' runs 'onEvent' on gmail.email_received, of a watcher on "
            "each sign-in to gmail, so each run of it is on a sign-in, and only such an event "
            "gives one. Remove onDemand, or move them to another workflow.",
        ),
        (
            {"runs": {"onEvent": {"cloudflare.deployed": {}}}},
            "workflows.1.inputs.0.type",
            "The workflow 'read_mail' runs 'onEvent', and its input 'account' is typed with "
            "the service 'gmail'. Only the event of a watcher on a sign-in to 'gmail' gives a "
            "sign-in.",
        ),
    ],
)
def test_the_check_refuses_a_workflow_on_a_sign_in_that_gets_no_sign_in(
    tmp_path, parts, key, reason
):
    paths = write_installation(
        tmp_path, "mailbox.yaml", lambda manifest: take_mail(manifest, **parts)
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert f"{tmp_path / 'mailbox.yaml'}: {key}: {reason}" in str(refused.value)


def test_the_check_refuses_a_second_sign_in_that_no_event_gives(tmp_path):
    class Calendar(service_registry.get("gmail")):
        host = "calendar.example"

    second = {"name": "agenda", "type": "calendar", "optional": True}
    paths = write_installation(
        tmp_path,
        "mailbox.yaml",
        lambda manifest: take_mail(manifest, inputs=[{"name": "account", "type": "gmail"}, second]),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert "workflows.1.inputs.1.type: The workflow 'read_mail' runs 'onEvent'" in str(
        refused.value
    )


def test_the_check_refuses_a_field_of_an_event_that_is_a_word_of_druks(tmp_path):
    path = write_manifest(
        tmp_path,
        "gmail-watch-inbox.yaml",
        lambda manifest: manifest["emits"].update(fields=["sign_in"]),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert "A field of an event cannot take the name 'sign_in'." in str(refused.value)


def list_features_twice(manifest):
    list_features(manifest, key=True)
    manifest["records"][1]["fields"].append({"name": "features", "type": "Feature", "many": True})
    manifest["workflows"].append(
        {
            "name": "note_product",
            "record": "Product",
            "steps": [{"name": "note", "run": "true", "outputs": [{"name": "features"}]}],
        }
    )


def test_the_check_accepts_two_records_that_list_one_record(tmp_path):
    check_manifests(write_installation(tmp_path, "peer-tracker.yaml", list_features_twice))


def add_a_record(manifest, name, **field):
    manifest["records"].append(
        {"name": name, "fields": [{"name": "title", "type": "text"} | field]}
    )


def list_records_in_a_circle(manifest):
    for name, listed in pairwise(["Alpha", "Beta", "Gamma", "Alpha"]):
        manifest["records"].append(
            {
                "name": name,
                "fields": [
                    {"name": "code", "type": "slug", "key": True},
                    {"name": "rows", "type": listed, "many": True},
                ],
            }
        )


def default_to_rows_in_a_circle(manifest):
    list_records_in_a_circle(manifest)
    default_to_rows_of(manifest, "Alpha")


def default_to_rows_of_their_own_record(manifest):
    fields(manifest).append({"name": "peers", "type": "Peer", "many": True})
    default_to_rows_of(manifest, "Peer")


def default_to_rows_of(manifest, record):
    inputs(manifest).append(
        {"name": "rows", "type": record, "many": True, "optional": True, "default": []}
    )


def list_features_in_two_fields(manifest):
    list_features(manifest, key=True)
    fields(manifest).append({"name": "extras", "type": "Feature", "many": True})


def name_the_app_team(manifest):
    manifest.update(name="team")
    add_a_record(manifest, "Members")


LONG_RECORD = "R" + "x" * 50


def rank_two_records_with_one_instruction(manifest):
    """Peer holds its rank as a number, and Product holds it as a text."""
    fields(manifest).append({"name": "rank", "type": "number"})
    manifest["records"][1]["fields"].append({"name": "rank", "type": "text"})
    manifest["instructions"].append(
        {"name": "rank", "prompt": "Rank it.", "outputs": [{"name": "rank"}]}
    )
    for record in ("Peer", "Product"):
        manifest["workflows"].append(
            {
                "name": f"rank_{record.lower()}",
                "record": record,
                "steps": [{"name": "judge", "instruction": "rank"}],
            }
        )


@pytest.mark.parametrize(
    ("change", "key", "reason"),
    [
        (
            lambda manifest: fields(manifest).append({"name": "code", "type": "slug", "key": True}),
            "records.0",
            "The fields repo and code each have 'key'. A record has at most one key. Keep "
            "one of them.",
        ),
        (
            lambda manifest: fields(manifest)[0].update(many=True),
            "records.0.fields.0",
            "The field 'repo' has 'key' and 'many'. A key holds one value. Remove one of the two.",
        ),
        (
            lambda manifest: add_a_record(manifest, "Memo", type="Peer", key=True),
            "records.2.fields.0",
            "The key 'title' has the record 'Peer' as its type. A key is a value of the "
            "row itself, not a link to another row. Give the key a type such as 'slug' or "
            "'text'.",
        ),
        (
            lambda manifest: add_a_record(manifest, "my record"),
            "records.2.name",
            "'my record' is not the name of a record. Use letters, digits and underscores, "
            "and start with a letter, such as PeerRepo.",
        ),
        (
            lambda manifest: add_a_record(manifest, "text"),
            "records.2.name",
            "A record cannot take the name 'text'. It is a type of a field. Give the "
            "record another name.",
        ),
        (
            lambda manifest: add_a_record(manifest, "guest"),
            "records.2.name",
            "A record cannot take the name 'guest'. It is a type of a field. Give the "
            "record another name.",
        ),
        (
            lambda manifest: add_a_record(manifest, "gmail"),
            "records.2.name",
            "A record cannot take the name 'gmail'. It is the name of a service. Give the "
            "record another name.",
        ),
        (
            lambda manifest: fields(manifest).append({"name": "first name", "type": "text"}),
            "records.0.fields.5.name",
            "'first name' is not a slug. Use lowercase letters, digits and underscores, "
            "such as cloudflare.",
        ),
        (
            lambda manifest: fields(manifest)[1].update(maxLength=0),
            "records.0.fields.1.maxLength",
            "The number 0 is below 1. Give 1 or more, or remove the number.",
        ),
        (
            lambda manifest: fields(manifest)[3].update(minimum=1),
            "records.0.fields.3",
            "'notes' has 'minimum', and Druks reads it only for a value of the type "
            "'number'. Remove 'minimum'.",
        ),
        (
            lambda manifest: fields(manifest).append(
                {"name": "stars", "type": "number", "minimum": 5, "maximum": 1}
            ),
            "records.0.fields.5",
            "'stars' has the minimum 5 above the maximum 1, so no number fits. Correct one "
            "of the two.",
        ),
        (
            lambda manifest: fields(manifest).append({"name": "profile", "type": "text"}),
            "records.0.fields",
            "The name 'profile' is here twice. Give one of the two another name.",
        ),
        (
            list_records_in_a_circle,
            "records.3",
            "These records list each other with no end: 'Beta' lists 'Gamma', 'Gamma' lists "
            "'Alpha', 'Alpha' lists 'Beta'. Remove one of these 'many' fields.",
        ),
        (
            default_to_rows_in_a_circle,
            "records.3",
            "These records list each other with no end: 'Beta' lists 'Gamma', 'Gamma' lists "
            "'Alpha', 'Alpha' lists 'Beta'. Remove one of these 'many' fields.",
        ),
        (
            rank_two_records_with_one_instruction,
            "instructions.1.outputs.0",
            "The output 'rank' has only a name, and the workflows that use the "
            "instruction 'rank' do not give it one type. Give the output a 'type'.",
        ),
        (
            lambda manifest: manifest["records"].append(
                {"name": "Actions", "fields": [{"name": "title", "type": "text"}]}
            ),
            "records.2.name",
            "A record cannot take the name 'Actions'. Druks keeps that name for its own "
            "routes of each app. Give the record another name.",
        ),
        (
            lambda manifest: fields(manifest).append(
                {"name": "peers", "type": "Peer", "many": True}
            ),
            "records.0.fields.5",
            "The field 'peers' lists the record 'Peer' that holds it. A row cannot belong "
            "to a row of its own record. List another record.",
        ),
        (
            default_to_rows_of_their_own_record,
            "records.0.fields.5",
            "The field 'peers' lists the record 'Peer' that holds it. A row cannot belong "
            "to a row of its own record. List another record.",
        ),
        (
            list_features_in_two_fields,
            "records.0.fields.6",
            "The fields 'features' and 'extras' both list the record 'Feature'. A listed row "
            "names only the row that lists it, so the two fields would hold the same rows. "
            "Keep one of the two, or list another record.",
        ),
        (
            lambda manifest: fields(manifest).append({"name": "n" * 64, "type": "text"}),
            "records.0.fields.5.name",
            f"The field '{'n' * 64}' makes a column of that name, and Postgres keeps only 63 "
            "characters of a name. Give the field a shorter name.",
        ),
        (
            lambda manifest: add_a_record(manifest, LONG_RECORD),
            "records.2.name",
            f"The record '{LONG_RECORD}' makes the name 'peer_tracker_{LONG_RECORD.lower()}' in "
            "the database, and Postgres keeps only 63 characters of a name. Give the record a "
            "shorter name.",
        ),
        (
            name_the_app_team,
            "records.2.name",
            "The record 'Members' makes the table 'team_members', and Druks or a Python app "
            "has a table with that name. Give this record another name.",
        ),
        (
            lambda manifest: manifest["records"][0].update(columns=["repo", "owner"]),
            "records.0.columns",
            "The column 'owner' of 'Peer' is no field of the record. Name a field of the "
            "record, or 'status'.",
        ),
        (
            lambda manifest: manifest["records"][0].update(columns=["repo", "notes", "notes"]),
            "records.0.columns",
            "The column 'notes' of 'Peer' is here twice. Name it once.",
        ),
        (
            lambda manifest: manifest["records"][0].update(columns=["repo", "profile"]),
            "records.0.columns",
            "The column 'profile' of 'Peer' is a markdown field, and a cell of a list holds "
            "one line. Remove the column, or give the field the type 'text'.",
        ),
        (
            lambda manifest: manifest["records"][0].update(columns=["notes", "status"]),
            "records.0.columns",
            "The columns of 'Peer' leave out its key 'repo'. The key links a row of the list "
            "to its page. Add the key to 'columns'.",
        ),
        (
            lambda manifest: (
                manifest["records"][1]["fields"].append(
                    {"name": "title", "type": "text", "editable": True}
                ),
                manifest["records"][1].update(columns=["title"]),
            ),
            "records.1.columns",
            "The columns of 'Product' leave out its key 'name'. The key links a row of the list "
            "to its page. Add the key to 'columns'.",
        ),
        (
            lambda manifest: manifest["records"][1]["fields"].append(
                {"name": "names", "type": "text", "many": True, "title": True}
            ),
            "records.1.fields.2.title",
            "A title names one row. Give it a single text, slug or repository.",
        ),
        (
            lambda manifest: manifest["records"][1]["fields"].append(
                {"name": "rank", "type": "number", "title": True}
            ),
            "records.1.fields.2.title",
            "A title names one row. Give it a single text, slug or repository.",
        ),
        (
            lambda manifest: fields(manifest)[0].update(title=True),
            "records.0.fields",
            "Druks makes the key from the title. Give the record a separate text or slug key "
            "without choices.",
        ),
    ],
)
def test_the_check_refuses_a_name_or_a_list_that_no_table_can_hold(tmp_path, change, key, reason):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == f"{tmp_path / 'peer-tracker.yaml'}: {key}: {reason}"


def inputs(manifest):
    return manifest["workflows"][0]["inputs"]


@pytest.mark.parametrize(
    ("change", "key", "reason"),
    [
        (
            lambda manifest: manifest["instructions"].append(
                {"name": "scout", "prompt": "Look.", "outputs": [{"name": "verdict"}]}
            ),
            "instructions.1.outputs.0",
            "The output 'verdict' has only a name, and no step uses the instruction "
            "'scout', so nothing gives its type. Give the output a 'type'.",
        ),
        (
            lambda manifest: inputs(manifest).append({"name": "since", "type": "time"}),
            "workflows.0.inputs.1.name",
            "An input or an output cannot take the name 'since'. Druks gives each run the "
            "value workflow.since. Give it another name.",
        ),
        (
            lambda manifest: manifest["workflows"][0]["outputs"].append(
                {"name": "brief", "type": "text"}
            ),
            "workflows.0.outputs.1.name",
            "The workflow has an input and an output with the name 'brief'. Give the "
            "output another name.",
        ),
        (
            lambda manifest: inputs(manifest)[0].pop("type"),
            "workflows.0.inputs.0",
            "The input 'brief' has only a name, and the workflow has no field of a record "
            "with that name. Give the input a 'type'.",
        ),
        (
            lambda manifest: manifest.update(name="start"),
            "name",
            "The action 'start_compare_peer' of the app starts with the name of the app, "
            "'start'. Druks puts the name of the app before each action, so it cannot tell "
            "the two apart. Give the app another name.",
        ),
        (
            lambda manifest: fields(manifest)[4].update(many=True),
            "workflows.1.runs.onSchedule",
            "The field 'due' holds more than one time, and a run starts at one time. Remove "
            "'many' from the field, or name another 'time' field.",
        ),
        (
            lambda manifest: step(manifest, "tabulate").update(
                outputs=[{"name": "notes", "type": "number"}]
            ),
            "workflows.0.steps.1",
            "The output 'notes' has the name of a field of the record, and its 'type' or its "
            "'many' is not that of the field. The workflow writes the output to the field. Remove "
            "the 'type' of the output, or give the output another name.",
        ),
        (
            lambda manifest: inputs(manifest).append({"name": "due", "type": "text"}),
            "workflows.0.inputs.1",
            "The input 'due' has the name of a field of the record, and its 'type' or its "
            "'many' is not that of the field. The workflow writes the input to the field. Remove "
            "the 'type' of the input, or give the input another name.",
        ),
    ],
)
def test_the_check_refuses_a_name_that_the_app_of_the_file_cannot_hold(
    tmp_path, change, key, reason
):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == f"{tmp_path / 'peer-tracker.yaml'}: {key}: {reason}"


def link_a_record_with_no_key(manifest):
    add_a_record(manifest, "Memo")
    fields(manifest).append({"name": "memo", "type": "Memo"})


@pytest.mark.parametrize(
    ("change", "key", "reason"),
    [
        (
            link_a_record_with_no_key,
            "records.0.fields.5.type",
            "'memo' links to the record 'Memo', and 'Memo' has no key, so no value names "
            "one of its rows. Give 'Memo' a field with 'key: true'.",
        ),
        (
            lambda manifest: inputs(manifest).append(
                {"name": "due", "optional": True, "default": "soon"}
            ),
            "workflows.0.inputs.1.default",
            "The default \"soon\" of the input 'due' does not fit its type, its choices "
            "or its limits. Give a default that fits, or remove it.",
        ),
    ],
)
def test_the_check_refuses_a_value_that_an_add_cannot_write(tmp_path, change, key, reason):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == f"{tmp_path / 'peer-tracker.yaml'}: {key}: {reason}"


def test_the_check_refuses_a_uses_step_when_nothing_gives_a_required_input(tmp_path):
    paths = write_installation(tmp_path)
    write_manifest(
        tmp_path,
        "wrangler-deploy-repo.yaml",
        lambda manifest: manifest["inputs"].extend(
            [
                {"name": "zone", "type": "text"},
                {"name": "region", "type": "text", "optional": True},
                {"name": "plan", "type": "text", "default": "free"},
            ]
        ),
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    reason = (
        "The Step file 'wrangler-deploy-repo' needs the input 'zone', and no input, field "
        "or earlier output has that name. Give the workflow an input, a field of its "
        "record or an output of an earlier step with the name 'zone'."
    )
    assert str(refused.value).splitlines() == [
        f"{tmp_path / 'peer-tracker.yaml'}: workflows.0.steps.3.uses: {reason}",
        f"{tmp_path / 'peer-tracker.yaml'}: workflows.2.steps.0.uses: {reason}",
    ]


def test_the_check_accepts_a_record_name_that_another_app_file_has(tmp_path):
    paths = write_installation(tmp_path)
    rivals = tmp_path / "rivals.yaml"
    rivals.write_text(
        "apiVersion: druks/v1\nkind: App\nname: rivals\n"
        "records:\n  - name: Peer\n    fields:\n      - name: title\n        type: text\n"
    )

    manifests = check_manifests([*paths, rivals])

    holders = [
        path.name
        for path, manifest in manifests.items()
        if manifest.kind == "App" and "Peer" in [record.name for record in manifest.records]
    ]
    assert holders == ["peer-tracker.yaml", "rivals.yaml"]


def test_the_check_refuses_two_records_of_a_file_with_one_name_in_snake_case(tmp_path):
    rivals = tmp_path / "rivals.yaml"
    rivals.write_text(
        "apiVersion: druks/v1\nkind: App\nname: rivals\n"
        "records:\n"
        "  - {name: LeadNote, fields: [{name: title, type: text}]}\n"
        "  - {name: Lead_Note, fields: [{name: title, type: text}]}\n"
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([rivals])

    assert str(refused.value) == (
        f"{rivals}: records.1.name: The record name 'Lead_Note' is taken by another record "
        "of this file. A file has one record of each name, because 'lead_note' is the type "
        "of its runs and the name of its table. Give this record another name."
    )


def test_the_check_refuses_a_record_whose_table_starts_with_another_app_file(tmp_path):
    shorter = tmp_path / "a.yaml"
    shorter.write_text(
        "apiVersion: druks/v1\nkind: App\nname: a\n"
        "records: [{name: b_C, fields: [{name: title, type: text}]}]\n"
    )
    longer = tmp_path / "a_b.yaml"
    longer.write_text(
        "apiVersion: druks/v1\nkind: App\nname: a_b\n"
        "records: [{name: C, fields: [{name: title, type: text}]}]\n"
    )

    with pytest.raises(ManifestError) as refused:
        check_manifests([shorter, longer])

    assert str(refused.value) == (
        f"{shorter}: records.0.name: The record 'b_C' makes the table 'a_b_c', and each "
        "table that starts with 'a_b_' belongs to the App file 'a_b'. Give this record "
        "another name."
    )


def test_the_check_accepts_a_record_whose_table_starts_with_a_shorter_app_file(tmp_path):
    shorter = tmp_path / "a.yaml"
    shorter.write_text(
        "apiVersion: druks/v1\nkind: App\nname: a\n"
        "records: [{name: D, fields: [{name: title, type: text}]}]\n"
    )
    longer = tmp_path / "a_b.yaml"
    longer.write_text(
        "apiVersion: druks/v1\nkind: App\nname: a_b\n"
        "records: [{name: C, fields: [{name: title, type: text}]}]\n"
    )

    check_manifests([shorter, longer])


def test_the_check_refuses_a_name_that_an_installed_file_has_taken(tmp_path):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_installation(installation)
    newcomer = tmp_path / "mail.yaml"
    newcomer.write_text(EXAMPLES["mailgun.yaml"])

    check_manifests([newcomer])
    with pytest.raises(ManifestError) as refused:
        check_manifests([newcomer], installation=installation)

    assert str(refused.value) == (
        f"{newcomer}: name: The name 'mailgun' is taken by {installation / 'mailgun.yaml'}. "
        "An installation has one part of each name. Give this one another name."
    )


def test_a_given_file_replaces_the_installed_file_with_its_file_name(tmp_path):
    installation = tmp_path / "manifests"
    installation.mkdir()
    write_installation(
        installation, "wrangler-deploy-repo.yaml", lambda manifest: manifest.update(secrets=["x.y"])
    )
    (tmp_path / "new").mkdir()

    check_manifests(
        [write_manifest(tmp_path / "new", "wrangler-deploy-repo.yaml")], installation=installation
    )


def test_the_check_refuses_an_installation_folder_that_does_not_exist(tmp_path):
    with pytest.raises(ManifestError) as refused:
        check_manifests(
            [write_manifest(tmp_path, "mailgun.yaml")], installation=tmp_path / "manifests"
        )

    assert str(refused.value) == f"{tmp_path / 'manifests'}: The folder does not exist."


def test_the_check_refuses_a_package_that_two_app_files_name(tmp_path):
    files = ("peer-tracker.yaml", "mailbox.yaml")
    paths = [
        write_manifest(
            tmp_path,
            name,
            (lambda manifest: manifest.update(python="json")) if name in files else None,
        )
        for name in EXAMPLES
    ]

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert str(refused.value) == (
        f"{tmp_path / 'mailbox.yaml'}: python: The package 'json' is the package of "
        f"{tmp_path / 'peer-tracker.yaml'}. A package belongs to one app. Name another "
        "package, or remove 'python'."
    )


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"\xff", "The file is not UTF-8 text. Save it as UTF-8."),
        (
            b"[" * 5000,
            "The file holds too many values inside each other. Write it with fewer levels.",
        ),
    ],
)
def test_the_check_refuses_a_file_that_it_cannot_read(tmp_path, content, reason):
    path = tmp_path / "broken.yaml"
    path.write_bytes(content)

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == f"{path}: {reason}"


def test_the_check_refuses_a_key_that_a_file_has_twice(tmp_path):
    path = tmp_path / "mailgun.yaml"
    path.write_text(EXAMPLES["mailgun.yaml"] + "host: api.example.com\n")

    with pytest.raises(ManifestError) as refused:
        check_manifests([path])

    assert str(refused.value) == f"{path}: line 9: The key 'host' is here twice. Keep one of them."


def test_the_check_reports_every_refusal_of_every_file(tmp_path):
    def break_twice(manifest):
        manifest.update(name="Mailgun Mail")
        del manifest["host"]

    service = write_manifest(tmp_path, "mailgun.yaml", break_twice)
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


def start_with_an_unknown_record(manifest):
    manifest["workflows"][0]["runs"]["onRecordChange"] = ["Deal"]
    inputs(manifest).append({"name": "urgency", "type": "text"})


def type_an_input_twice_and_never_start(manifest):
    manifest["workflows"][1]["inputs"][0].update(type="number")
    schedule(manifest, runs={"onSchedule": "0 9 30 2 *"})


@pytest.mark.parametrize(
    ("change", "keys"),
    [
        (
            start_with_an_unknown_record,
            ["workflows.0.inputs.1", "workflows.0.runs.onRecordChange"],
        ),
        # The add form comes after each workflow that gives it an input.
        (
            type_an_input_twice_and_never_start,
            ["workflows.3.runs.onSchedule", "workflows.1.inputs.0"],
        ),
    ],
)
def test_the_check_reports_the_refusals_of_an_app_file_in_the_order_of_its_rules(
    tmp_path, change, keys
):
    paths = write_installation(tmp_path, "peer-tracker.yaml", change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    assert [refusal.key for refusal in refused.value.refusals] == keys


def test_the_check_names_a_kind_that_it_has_no_rules_for(tmp_path):
    """An Agent file has its own pool of names, so ``check_files`` keeps it out of the set."""
    path = tmp_path / "scout.md"
    agent = AgentFile.parse(
        "---\napiVersion: druks/v1\nkind: Agent\nname: scout\nlabel: Scout\n"
        "description: Finds leads.\n---\nFind leads.\n"
    )

    with pytest.raises(ManifestError) as refused:
        Installation(ManifestSet({path: agent}), lint=False).list_refusals()

    assert str(refused.value) == f"{path}: The check has no rules for the kind 'Agent'."


def test_the_check_reports_the_name_of_a_file_before_its_contents(tmp_path):
    second = write_manifest(
        tmp_path, "lead-desk.yaml", lambda manifest: step(manifest, "send").update(actor="boss")
    ).rename(tmp_path / "second.yaml")
    first = write_manifest(tmp_path, "lead-desk.yaml")

    with pytest.raises(ManifestError) as refused:
        check_manifests([first, second])

    assert [(refusal.path, refusal.key) for refusal in refused.value.refusals] == [
        (second, "name"),
        (second, "workflows.0.steps.2.actor"),
    ]


def test_the_command_prints_ok_for_each_file_and_exits_non_zero_on_a_refusal(
    tmp_path, monkeypatch, capsys
):
    # An author checks a file in a folder with no druks.toml, no .env and no secrets key.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DRUKS_SECRETS_KEY", raising=False)
    good = write_manifest(tmp_path, "mailgun.yaml")
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(good)])
    cli.main()
    assert capsys.readouterr().out == f"{good}: ok\n"

    bad = write_manifest(tmp_path, "gmail-watch-inbox.yaml", lambda manifest: manifest.pop("run"))
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(bad)])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert f"{bad}: A Watcher file has one of 'run' and 'call'" in str(exited.value.code)

    installation = tmp_path / "manifests"
    installation.mkdir()
    (installation / "mail.yaml").write_text(EXAMPLES["mailgun.yaml"])
    monkeypatch.setattr(
        sys, "argv", ["druks", "check", "manifest", str(good), "--installation", str(installation)]
    )
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert f"{good}: name: The name 'mailgun' is taken" in str(exited.value.code)


def test_the_command_checks_an_installed_app_as_a_sub_command_of_check(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["druks", "check", "app", "field_notes"])
    cli.main()
    assert capsys.readouterr().out == "field_notes: ok\n"

    monkeypatch.setattr(sys, "argv", ["druks", "check-app", "field_notes"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == 2


def write_script(folder, script, shell):
    """Write a Step file that holds ``script``."""
    return write_manifest(
        folder,
        "wrangler-deploy-repo.yaml",
        lambda manifest: manifest.update(run=script, shell=shell),
    )


@pytest.mark.parametrize(
    ("name", "change", "key", "reason"),
    [
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(run="rows = []\nprint(rows\n"),
            "workflows.0.steps.1.run",
            "Line 2 is not Python: '(' was never closed.",
        ),
        (
            "wrangler-deploy-repo.yaml",
            lambda manifest: manifest.update(run="cd site\nif true; then\n"),
            "run",
            "Line 3 is not bash: syntax error",
        ),
        (
            "peer-tracker.yaml",
            lambda manifest: step(manifest, "tabulate").update(run=DEEP_CODE),
            "workflows.0.steps.1.run",
            "The code holds too many expressions inside each other for Python to read. Correct it.",
        ),
    ],
)
def test_the_check_refuses_a_script_that_does_not_parse(tmp_path, name, change, key, reason):
    paths = write_installation(tmp_path, name, change)

    with pytest.raises(ManifestError) as refused:
        check_manifests(paths)

    # The words after the line are those of Python and of bash, and bash changes them.
    (refusal,) = str(refused.value).splitlines()
    assert refusal.startswith(f"{tmp_path / name}: {key}: {reason}")


def test_the_check_accepts_a_script_that_bash_only_warns_about(tmp_path):
    check_manifests([write_script(tmp_path, "cat <<EOF\nhello\n", "bash")])


def test_only_the_command_refuses_a_script_that_parses_and_fails_the_lint(tmp_path, monkeypatch):
    path = write_script(tmp_path, "import os\n\nprint('{}')\n", "python")

    check_manifests([path])

    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert f"{path}: run: Line 1: ruff F401: " in str(exited.value.code)

    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path), "--no-lint"])
    cli.main()


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck is not installed")
def test_the_command_refuses_a_bash_script_that_fails_the_lint(tmp_path, monkeypatch):
    path = write_script(tmp_path, "echo $1\n", "bash")
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    assert f"{path}: run: Line 1: shellcheck SC2086: " in str(exited.value.code)


def test_the_command_names_the_linter_that_is_not_installed(tmp_path, monkeypatch):
    path = write_script(tmp_path, "echo hello\n", "bash")
    # The folder holds bash, which parses the script, and no shellcheck.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "bash").symlink_to(shutil.which("bash"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    assert str(exited.value.code) == (
        "druks check manifest:\nshellcheck is not installed, and 'druks check manifest' "
        "lints each bash script with it. Install shellcheck, or pass --no-lint."
    )


def test_the_command_says_that_the_linter_stopped_with_an_error(tmp_path, monkeypatch):
    path = write_script(tmp_path, "print('{}')\n", "python")
    # An older ruff refuses an option that it does not know, and prints no finding.
    monkeypatch.setattr(constants, "RUFF", [*constants.RUFF, "--no-such-option"])
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    refusal = str(exited.value.code)
    assert refusal.startswith(
        "druks check manifest:\nruff did not lint the script of 'run': error: unexpected "
        "argument '--no-such-option'"
    )
    assert refusal.endswith("Install a newer ruff, or pass --no-lint.")


@pytest.fixture
def install(tmp_path, monkeypatch):
    """A folder with a druks.toml, where ``druks check manifest --step`` runs. The command
    loads no app here: ``tried`` holds the arguments of each step that it runs, and the
    step gives ``tried.answer``, or raises it."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DRUKS_CONFIG", raising=False)
    monkeypatch.setenv("DRUKS_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "druks.toml").write_text("")
    # The command configures the settings of the process.
    monkeypatch.setattr("druks.settings._settings", druks.settings._settings)
    monkeypatch.setattr("druks.apps.loader.load_installed_apps", lambda checked: None)
    tried = SimpleNamespace(calls=[], answer={"answer": {}})

    async def check_step(manifests, name, sample, username):
        tried.calls.append((list(manifests), name, sample, username))
        if isinstance(tried.answer, BaseException):
            raise tried.answer
        return tried.answer

    monkeypatch.setattr("druks.manifests.steps.check_step", check_step)
    return tried


def run_step(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", *map(str, arguments)])
    cli.main()


def test_the_command_runs_a_step_on_the_sample_as_the_person_and_prints_the_answer(
    tmp_path, monkeypatch, capsys, install
):
    path = write_manifest(tmp_path, "mailgun.yaml")
    sample = tmp_path / "sample.json"
    sample.write_text('{"workflow": {"repo": "getdruks/druks"}}')
    install.answer = {"answer": {"stars": 3}}

    run_step(monkeypatch, path, "--step", "send.mail", "--input", sample, "--account", "ana")

    assert install.calls == [([path], "send.mail", {"workflow": {"repo": "getdruks/druks"}}, "ana")]
    assert capsys.readouterr().out == f'{path}: ok\n{{\n  "stars": 3\n}}\n'


def test_the_command_prints_a_prompt_and_a_skipped_step(tmp_path, monkeypatch, capsys, install):
    path = write_manifest(tmp_path, "mailgun.yaml")
    install.answer = {"prompt": "Sum up <workspace.repo_path>.", "outputs": {"type": "object"}}

    run_step(monkeypatch, path, "--step", "sum.up", "--account", "ana")

    out = capsys.readouterr().out
    assert "Sum up <workspace.repo_path>.\n" in out
    assert out.endswith('The answer that the step expects:\n{\n  "type": "object"\n}\n')
    install.answer = {"skipped": "one of its needs is empty: stars, repo"}
    run_step(monkeypatch, path, "--step", "sum.up", "--account", "ana")
    assert capsys.readouterr().out.endswith(
        "sum.up: skipped, because one of its needs is empty: stars, repo\n"
    )


def test_a_step_that_fails_exits_non_zero_with_the_reason_of_a_run(tmp_path, monkeypatch, install):
    path = write_manifest(tmp_path, "mailgun.yaml")
    error = FatalError("The step 'look' printed an answer that does not fit.")
    install.answer = error

    with pytest.raises(SystemExit) as exited:
        run_step(monkeypatch, path, "--step", "look.at", "--account", "ana")

    assert exited.value.code == f"druks check manifest --step: {error}"


def test_a_file_that_the_check_refuses_runs_no_step(tmp_path, monkeypatch, install):
    bad = write_manifest(tmp_path, "gmail-watch-inbox.yaml", lambda manifest: manifest.pop("run"))

    with pytest.raises(SystemExit) as exited:
        run_step(monkeypatch, bad, "--step", "look.at", "--account", "ana")

    assert f"{bad}: A Watcher file has one of 'run' and 'call'" in str(exited.value.code)
    assert install.calls == []


def test_the_step_needs_an_account(tmp_path, monkeypatch, install):
    path = write_manifest(tmp_path, "mailgun.yaml")

    with pytest.raises(SystemExit) as exited:
        run_step(monkeypatch, path, "--step", "a.b")

    assert "--step needs --account, the username of the person" in str(exited.value.code)
    assert install.calls == []


def test_the_step_needs_a_configured_install(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DRUKS_CONFIG", raising=False)
    path = write_manifest(tmp_path, "mailgun.yaml")

    with pytest.raises(SystemExit) as exited:
        run_step(monkeypatch, path, "--step", "a.b", "--account", "ana")

    assert str(exited.value.code).startswith(
        "druks check manifest: --step needs a configured install"
    )


def test_a_prompt_with_no_box_prints_each_read_of_the_workspace():
    template = get_template_from_text("Open {{ workspace.repo_path }} in {{ workspace }}.")

    assert template.render(workspace=NoBox()) == "Open <workspace.repo_path> in <workspace>."


async def test_a_prompt_reads_a_field_and_an_output_before_dict_methods():
    template = get_template_from_text("Change {{ record.copy }} to {{ workflow.update }}.")

    prompt = await template.render_async(record={"copy": "red"}, workflow={"update": "blue"})

    assert prompt == "Change red to blue."


@pytest.mark.parametrize(("is_typed", "expected"), [(False, "0"), (True, 0)])
async def test_a_value_reads_the_field_named_copy(is_typed, expected):
    template = get_template_from_text("{{ record.copy }}", is_typed=is_typed)

    assert await template.render_async(record={"copy": 0}) == expected


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("/d/([^/]+)|[?&]id=([^&]+)", "abc"),
        ("id=()([^&]+)", ""),
    ],
)
async def test_a_search_gives_the_first_group_that_matched(pattern, expected):
    template = get_template_from_text(
        "{{ workflow.link | regex_search(workflow.pattern) }}", is_typed=True
    )
    workflow = {"link": "/open?id=abc&id=xyz", "pattern": pattern}

    assert await template.render_async(workflow=workflow) == expected


async def test_a_search_with_no_match_gives_none():
    template = get_template_from_text("{{ record.text | regex_search('tag=') }}", is_typed=True)

    assert await template.render_async(record={"text": "No link."}) is None


async def test_the_regex_filters_read_an_empty_value_as_empty_text():
    template = get_template_from_text(
        "{{ workflow.link | regex_search('^$') == '' and workflow.link | regex_escape == '' }}",
        is_typed=True,
    )

    assert await template.render_async(workflow={"link": None})
    assert await template.render_async(workflow={})


async def test_a_time_field_as_text_compares_with_now_on_either_side():
    template = get_template_from_text("{{ record.t < now and now > record.t }}", is_typed=True)
    now = TemplateTime.fromisoformat("2026-03-01T10:00:00Z")

    assert await template.render_async(record={"t": "2026-03-01T11:00:00+02:00"}, now=now)


async def test_time_compares_two_fields_and_reads_a_time_without_an_offset_as_utc():
    template = get_template_from_text("{{ time(record.a) < record.b }}", is_typed=True)
    record = {"a": "2026-03-01T10:00:00", "b": "2026-03-01T09:00:00-02:00"}

    assert await template.render_async(record=record)


@pytest.mark.parametrize(
    ("slug", "service", "file_name"),
    [
        ("google_calendar", "GoogleCalendar", "google-calendar-new-events.yaml"),
        ("google_drive", "GoogleDrive", "google-drive-new-files.yaml"),
        ("notion", "Notion", "notion-new-pages.yaml"),
        ("notion", "Notion", "notion-edited-pages.yaml"),
        ("outlook_calendar", "OutlookCalendar", "outlook-calendar-new-events.yaml"),
        ("outlook_mail", "OutlookMail", "outlook-mail-new-emails.yaml"),
        ("postiz", "Postiz", "postiz-post-results.yaml"),
        ("sentry", "Sentry", "sentry-new-issues.yaml"),
        ("umami", "Umami", "umami-daily-visits.yaml"),
        ("zendesk", "Zendesk", "zendesk-new-tickets.yaml"),
    ],
)
def test_the_watcher_of_a_service_passes_the_check(declared_services, slug, service, file_name):
    # No app of the suite uses these services, so the test declares each one. Gmail is
    # declared already, and the events of the workflow editor hold its watcher.
    module = importlib.import_module(f"druks.services.{slug}")
    service_registry.register(getattr(module, service))

    assert file_name in [path.name for path in check_manifests([])]
