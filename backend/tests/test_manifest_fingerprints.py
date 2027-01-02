"""A run keeps the fingerprint of the files of its workflow, and Druks cancels a live run
whose workflow has another one at the next start. So the fingerprint of a file that did
not change stays the same from one version of Druks to the next. Do not update a digest
here to make a test pass: a changed digest cancels the live runs of each installation."""

import pytest
import yaml
from druks.manifests import spec

STEP_FILES = [
    """
apiVersion: druks/v1
kind: Step
name: wrangler-deploy-repo
inputs:
  - name: repo
    type: repository
  - {name: depth, type: number, default: 2, minimum: 1, maximum: 10}
outputs:
  - name: url
    type: text
access: [gmail.read]
secrets: [cloudflare.api_token]
shell: bash
run: |
  npx --yes wrangler@4 deploy
""",
    """
apiVersion: druks/v1
kind: Step
name: sum-up-a-peer
description: Sum up one peer.
inputs:
  - {name: repo, type: text}
outputs:
  - {name: summary, type: text, maxLength: 200}
prompt: "Sum up {{ workflow.repo }}."
skills: [alpha]
browser: {headless: true, readOnly: true}
""",
]
# The steps of each kind of work, and each key that only some of them take.
APP_FILE = """
apiVersion: druks/v1
kind: App
name: read_letters
records:
  - name: Letter
    fields:
      - {name: mail_id, type: text, key: true}
      - {name: label_ids, type: number, many: true}
      - {name: reader, type: user}
      - {name: body, type: markdown}
      - {name: copies, type: Copy, many: true}
      - {name: approval, type: approval, of: [body]}
  - name: Copy
    fields:
      - {name: title, type: text, key: true}
instructions:
  - name: draft_reply
    description: Write the reply.
    prompt: Draft a reply to {{ record.body }}.
    skills: [alpha]
    outputs:
      - {name: reply, type: markdown, label: The reply}
workflows:
  - name: read_letter
    record: Letter
    label: Read again
    agent: "{{ workflow.scout }}"
    sandbox: shared
    runs:
      onRecordAdd: true
      onRecordChange: [Letter]
      onSchedule: "*/5 * * * *"
      onWorkflowFinished: [sort_letters]
      onEvent:
        github.repo_pushed:
          when: "{{ event.to_default_branch }}"
          includeBots: true
          subject: "{{ event.repo }}"
          actor: "{{ event.sender_id }}"
          inputs: {folder: "{{ event.branch }}"}
      onDemand: true
      skipUnchanged: true
    needs: [body]
    inputs:
      - {name: scout, type: agent, optional: true}
      - {name: folder, choices: [inbox, sent], default: inbox}
      - name: parts
        many: true
        optional: true
        fields:
          - {name: title, type: text}
          - {name: size, type: number, optional: true}
    outputs:
      - name: reply
      - {name: body, value: "{{ record.body }}"}
    steps:
      - name: read
        actor: reader
        call: mailhost.get_mail
        access: [mailhost.read]
        with:
          mail_id: "{{ record.mail_id }}"
          query: {folder: "{{ workflow.folder }}", limit: 5, labels: ["{{ record.mail_id }}", true]}
        outputs:
          - {name: body}
          - {name: sender_email, type: text, from: sender.email, optional: true}
        repeat:
          until: "{{ workflow.body != 'Pending' }}"
          every: 1
          times: 3
      - name: archive
        call: mailhost.archive_mail
        with: {mail_id: "{{ record.mail_id }}"}
        once: true
      - name: draft
        instruction: draft_reply
        services: [notes]
        announce: "Drafted {{ workflow.reply }}."
      - name: review
        ask: [reply]
        approves: approval
        requestChanges: draft
      - {name: publish, uses: wrangler-deploy-repo, needs: [body]}
      - name: assess
        uses: review-a-team
        forEach: {reviewer: "{{ record.label_ids }}"}
      - name: tabulate
        run: print("{}")
        shell: python
        secrets: [cloudflare.api_token]
        outputs:
          - {name: size, type: number}
      - name: drop
        when: "{{ record.body }}"
        remove: copies
        where: "{{ row.title == record.body }}"
      - name: save
        outputs:
          - name: copies
            value:
              - {title: "{{ record.body }}"}
      - {name: stop, when: "{{ workflow.size > 3 }}", fail: The letter is too long.}
  - name: sort_letters
    steps:
      - {name: sort, run: "true"}
"""
WORKFLOW_FILES = {
    "osv-scan-dependencies": """
apiVersion: druks/v1
kind: Workflow
name: osv-scan-dependencies
runs:
  onDemand: true
steps:
  - name: scan
    run: osv-scanner .
""",
    "scout-a-peer": """
apiVersion: druks/v1
kind: Workflow
name: scout-a-peer
description: Find a peer and publish it.
agent: peer-scout
runs:
  onDemand: true
  onSchedule: "0 0 1 1 *"
inputs:
  - {name: topic, type: text, label: The topic, help: What the peer does.}
outputs:
  - name: url
instructions:
  - name: suggest
    prompt: "Name a peer for {{ workflow.topic }}."
    outputs:
      - {name: repo, type: repository}
steps:
  - {name: pick, instruction: suggest}
  - {name: describe, uses: sum-up-a-peer, services: []}
  - {name: publish, uses: wrangler-deploy-repo}
  - {name: read, uses: read-a-repo}
""",
}
WATCHER_FILES = {
    "gmail-watch-inbox": """
apiVersion: druks/v1
kind: Watcher
name: gmail-watch-inbox
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: gmail.email_received
  label: An email arrives
  key: email_id
  title: subject
  fields: [email_id, subject, {name: sent_at, type: time}, {name: labels, type: text, many: true}]
run: |
  async def poll(gmail, position):
      return position, []
""",
    "acme-list-new-items": """
apiVersion: druks/v1
kind: Watcher
name: acme-list-new-items
watches: acme
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme.item_added
  fields: [title]
call: acme.list_new_items
with:
  folder: Billing
""",
}


def read(text):
    return spec.MANIFEST.validate_python(yaml.safe_load(text))


@pytest.fixture
def step_files():
    files = [read(text) for text in STEP_FILES]
    return {file.name: file for file in files}


@pytest.mark.parametrize(
    ("name", "fingerprint"),
    [
        ("read_letter", "da3a3c857f5c1cd84c5d0540fbc4d5e3c9b202d508769eaac8d64b6c55cece8e"),
        ("sort_letters", "f601567489b2044ead6cbd1fb681be5d27f8f66f3564d1313d8351e3fb3ade06"),
    ],
)
def test_a_workflow_of_an_app_file_keeps_its_fingerprint(name, fingerprint, step_files):
    [workflow] = [workflow for workflow in read(APP_FILE).workflows if workflow.name == name]

    assert workflow.get_fingerprint(step_files) == fingerprint


@pytest.mark.parametrize(
    ("name", "with_step_files", "fingerprint"),
    [
        (
            "osv-scan-dependencies",
            True,
            "ceffa52de8962e0d0daee530f9a5b9e12323f8fb8d50d05a132854db06dc2cd7",
        ),
        ("scout-a-peer", True, "22eb3fd6bf2209c1d880c4a34dc479c87a89575a4f0827a544f68ffc37966855"),
        ("scout-a-peer", False, "7181ab6668433e6d970985af1718b01a09f78ef4927b7f519ff8a5b1d585c265"),
    ],
)
def test_a_workflow_file_keeps_its_fingerprint(name, with_step_files, fingerprint, step_files):
    workflow = read(WORKFLOW_FILES[name])

    assert workflow.get_fingerprint(step_files if with_step_files else {}) == fingerprint


@pytest.mark.parametrize(
    ("name", "fingerprint"),
    [
        ("gmail-watch-inbox", "608dab85969be8e99073547d5ba8f9acb1e284015b8537e33c2edb1d38dae25a"),
        ("acme-list-new-items", "d9d70d25e73d95b79a71efcf33b577911c66243651cb95874fb908c1efea3955"),
    ],
)
def test_a_watcher_file_keeps_its_fingerprint(name, fingerprint, step_files):
    watcher = read(WATCHER_FILES[name])

    assert watcher.get_fingerprint(step_files) == fingerprint
