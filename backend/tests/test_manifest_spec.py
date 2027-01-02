"""What the models of a manifest file answer about the file, and what ``ManifestSet`` answers
about the files of one installation."""

from pathlib import Path

import pytest
import yaml
from druks.manifests import spec
from druks.manifests.check.step import (
    AskStepCheck,
    CallStepCheck,
    FailStepCheck,
    ForEachStepCheck,
    InstructionStepCheck,
    RemoveStepCheck,
    RunStepCheck,
    UsesStepCheck,
    ValueStepCheck,
    WorkflowStepCheck,
)
from druks.manifests.files import ManifestSet
from druks.services import Service, auth

APP = """
apiVersion: druks/v1
kind: App
name: post_board
fields:
  - {name: post_count, type: number, count: Post}
records:
  - name: Post
    fields:
      - {name: slug, type: text, key: true}
      - {name: state, choices: [draft, live], editable: true}
      - {name: campaign, type: Campaign}
      - {name: copies, type: Copy, many: true, editable: true}
      - {name: goes_out, type: time}
      - {name: channels, type: postcards, many: true}
  - name: Campaign
    fields:
      - {name: title, type: text, key: true}
      - {name: posts, type: Post, many: true}
  - name: Copy
    fields:
      - {name: text, type: markdown}
      - {name: size, type: number, count: Post}
  - name: Mail
    fields:
      - {name: mail_id, type: text, key: true}
    saves:
      onEvent: {gmail.email_received: {}}
  - name: Inbox
    fields:
      - {name: account, type: letterbox, key: true}
instructions:
  - name: draft
    prompt: Draft the post.
    outputs:
      - {name: copies}
      - {name: hook, type: text}
workflows:
  - name: write_post
    record: Post
    runs: {onRecordAdd: true, onSchedule: goes_out}
    inputs:
      - {name: state}
      - {name: tone, type: text, default: null}
      - {name: brief, type: text}
    outputs:
      - {name: url}
    steps:
      - {name: draft, instruction: draft}
      - {name: review, ask: [hook, campaign.title], requestChanges: draft}
      - {name: notify, run: "true", actor: brief, access: [gmail.read, slack]}
      - {name: read, run: "true", access: [github.read]}
      - {name: publish, uses: push-a-post}
      - {name: translate, uses: translate-a-post, forEach: {language: "{{ record.channels }}"}}
  - name: sort_mail
    record: Mail
    runs: {onSchedule: "0 9 * * *"}
    steps:
      - {name: sort, run: "true"}
"""
STEP = """
apiVersion: druks/v1
kind: Step
name: push-a-post
outputs:
  - {name: url, type: text}
  - {name: log, type: markdown}
run: "true"
"""
AGENT_STEP = """
apiVersion: druks/v1
kind: Step
name: sum-up-a-post
outputs:
  - {name: summary, type: text}
  - {name: report, type: markdown}
prompt: Sum up the post.
"""
# The two files call each other, which the check refuses.
WORKFLOW = """
apiVersion: druks/v1
kind: Workflow
name: translate-a-post
inputs:
  - {name: language, type: text}
outputs:
  - {name: translation, type: text, optional: true}
  - {name: url}
  - {name: summary}
  - {name: words}
instructions:
  - name: translate
    prompt: Translate the post.
    outputs:
      - {name: words, type: text, many: true, maxItems: 3}
steps:
  - {name: translate, instruction: translate}
  - {name: sum_up, uses: sum-up-a-post}
  - {name: share, uses: share-a-post}
"""
CALLER = """
apiVersion: druks/v1
kind: Workflow
name: share-a-post
outputs:
  - {name: url, type: text}
  - {name: words}
steps:
  - {name: translate, uses: translate-a-post}
"""
WATCHER = """
apiVersion: druks/v1
kind: Watcher
name: {name}
watches: gmail
access: [gmail.read]
runs: {{onSchedule: "*/5 * * * *"}}
emits:
  name: gmail.email_received
  fields: [email_id]
call: gmail.list_new
with: {{type: notion}}
"""
SERVICE = """
apiVersion: druks/v1
kind: Service
name: mailgun
host: api.mailgun.net
secrets:
  - {name: api_key}
"""


def read(text):
    return spec.MANIFEST.validate_python(yaml.safe_load(text))


def names(entries):
    return [entry.name for entry in entries]


@pytest.fixture
def services(declared_services):
    class Letterbox(Service):
        """A service that people sign in to."""

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://login.letterbox.example/authorize",
                token_endpoint="https://login.letterbox.example/token",
                identity_endpoint="https://login.letterbox.example/me",
                identity_key="email",
            )

    class Postcards(Service):
        """A service whose install grants Druks accounts."""

        @classmethod
        async def list_granted_accounts(cls) -> dict[str, str]:
            return {"17": "@card"}


@pytest.fixture
def app():
    return read(APP)


@pytest.fixture
def post(app):
    return app.records_by_name["Post"]


@pytest.fixture
def manifests(app):
    files = [
        app,
        *map(read, [STEP, AGENT_STEP, WORKFLOW, CALLER, SERVICE]),
        read(WATCHER.format(name="gmail-watch-inbox")),
        read(WATCHER.format(name="gmail-watch-again")),
    ]
    return ManifestSet({Path(f"{file.name}.yaml"): file for file in files})


def test_a_field_tells_what_it_holds(app, post, services):
    fields = post.fields_by_name
    records = app.records_by_name

    assert fields["state"].held_type == "text"
    assert fields["state"].type is None
    assert fields["goes_out"].held_type == "time"
    assert [name for name, field in fields.items() if field.holds_one("text")] == ["slug", "state"]
    assert [name for name, field in fields.items() if field.lists_rows(records)] == ["copies"]
    assert [name for name, field in fields.items() if field.links_to_row(records)] == ["campaign"]
    assert fields["channels"].find_account_service().slug == "postcards"
    assert not fields["channels"].find_sign_in_service()
    assert records["Inbox"].key_field.find_sign_in_service().slug == "letterbox"
    assert not fields["state"].find_sign_in_service()


def test_an_entry_gives_a_list_of_its_values(post):
    fields = post.fields_by_name

    assert fields["slug"].list_items("one") == ["one"]
    assert fields["slug"].list_items(None) == [None]
    assert fields["channels"].list_items(["a", "b"]) == ["a", "b"]


def test_an_input_with_a_null_default_has_a_default(app):
    inputs = app.workflows[0].inputs

    assert [entry.name for entry in inputs if entry.has_default] == ["tone"]


def test_a_path_stops_at_a_list_only_when_it_finds_a_field(app, post):
    records = app.records_by_name

    assert post.find_field(["slug"], records) is post.fields_by_name["slug"]
    title = records["Campaign"].fields_by_name["title"]
    assert post.find_field(["campaign", "title"], records) is title
    for path in ([], ["nothing"], ["copies", "text"], ["slug", "length"], ["campaign", "nothing"]):
        assert post.find_field(path, records) is None

    assert post.has_path(["copies", "text"], records)
    # A file cannot tell what a text holds.
    assert post.has_path(["slug", "length"], records)
    assert not post.has_path(["nothing"], records)
    assert not post.has_path(["copies", "nothing"], records)


def test_a_record_finds_a_field_of_the_rows_that_it_lists(app, post):
    records = app.records_by_name
    copies = post.fields_by_name["copies"]

    text = records["Copy"].fields_by_name["text"]
    assert post.find_listed_field("copies.text", records) == (copies, text)
    assert post.find_listed_field("copies.nothing", records) == (copies, None)
    assert post.find_listed_field("campaign.title", records) == (None, None)
    assert post.find_listed_field("slug", records) == (None, None)


def test_a_record_lists_its_columns_and_its_links(app, post):
    records = app.records_by_name

    assert names(post.list_link_fields(records)) == ["campaign"]
    assert names(post.list_column_fields(records)) == [
        "slug",
        "state",
        "campaign",
        "goes_out",
        "channels",
    ]
    # A counted field is no column.
    assert names(records["Copy"].list_column_fields(records)) == ["text"]


def test_a_record_holds_a_sign_in_when_its_key_is_typed_with_a_service(app, post, services):
    records = app.records_by_name

    assert records["Inbox"].holds_a_sign_in(records)
    assert not post.holds_a_sign_in(records)
    assert not records["Copy"].holds_a_sign_in(records)


def test_a_record_has_the_actions_that_its_workflows_and_fields_give(app):
    actions = {record.name: app.list_record_actions(record) for record in app.records}

    assert actions == {
        "Post": ["add", "edit", "remove", "list"],
        "Campaign": ["list"],
        "Copy": ["list"],
        # Only the events of ``saves`` add a mail.
        "Mail": ["remove", "list"],
        "Inbox": ["list"],
    }


def test_an_editable_list_of_rows_gives_no_edit(app, post):
    post.fields_by_name["state"].editable = False

    assert app.list_record_actions(post) == ["add", "remove", "list"]


def test_an_app_lists_the_workflows_that_a_new_row_starts(app, post):
    assert names(app.list_add_workflows(post)) == ["write_post"]
    assert app.list_add_workflows(app.records_by_name["Mail"]) == []


@pytest.mark.parametrize(
    ("step", "step_check"),
    [
        ({"run": "true"}, RunStepCheck),
        ({"instruction": "draft"}, InstructionStepCheck),
        ({"ask": ["hook"]}, AskStepCheck),
        ({"uses": "push-a-post"}, UsesStepCheck),
        ({"uses": "push-a-post", "forEach": {"post": "{{ workflow.posts }}"}}, ForEachStepCheck),
        ({"call": "gmail.list_new"}, CallStepCheck),
        ({"fail": "No."}, FailStepCheck),
        ({"remove": "copies", "where": "{{ row.text }}"}, RemoveStepCheck),
        ({"outputs": [{"name": "url", "value": "x"}]}, ValueStepCheck),
    ],
)
def test_a_step_chooses_its_check(step, step_check):
    workflow_step = spec.WorkflowStep.model_validate({"name": "one", **step})

    assert workflow_step.choose(WorkflowStepCheck.by_key) is step_check


def test_the_refusal_of_a_step_with_two_keys_names_them_in_the_order_of_the_format():
    keys = {"remove": "copies", "call": "gmail.list_new", "ask": ["hook"], "run": "true"}

    with pytest.raises(ValueError, match="The step has 'run' and 'ask' and 'call' and 'remove'."):
        spec.WorkflowStep.model_validate({"name": "one", **keys})


def test_runs_tells_a_cron_from_a_time_field(app):
    on_time, on_cron = app.workflows

    assert (on_time.runs.cron, on_time.runs.time_field) == (None, "goes_out")
    assert (on_cron.runs.cron, on_cron.runs.time_field) == ("0 9 * * *", None)
    assert (spec.Runs().cron, spec.Runs().time_field) == (None, None)
    # DBOS reads six fields, with the seconds first, and Druks takes five.
    assert spec.Runs(onSchedule="0 0 9 * * *").cron is None


def test_a_workflow_tells_what_its_steps_and_its_inputs_need(app, post):
    workflow = app.workflows[0]
    records = app.records_by_name

    assert workflow.uses_instruction("draft")
    assert not workflow.uses_instruction("push-a-post")
    # The ``access`` of a step with no ``actor`` is not of a user.
    assert workflow.list_user_sign_ins() == {"gmail", "slack"}
    assert workflow.list_input_declarations(records) == {
        "state": post.fields_by_name["state"],
        "tone": workflow.inputs[1],
        "brief": workflow.inputs[2],
    }


def test_an_ask_finds_what_types_each_value(app):
    workflow = app.workflows[0]
    records = app.records_by_name
    givers = app.instructions[0].outputs

    assert workflow.find_asked("hook", records, givers) is givers[1]
    assert workflow.find_asked("tone", records, givers) is workflow.inputs[1]
    title = records["Campaign"].fields_by_name["title"]
    assert workflow.find_asked("campaign.title", records, givers) is title
    # An input with only a name types nothing.
    assert workflow.find_asked("state", records, givers) is None
    assert read(WORKFLOW).find_asked("campaign.title", {}, givers) is None


@pytest.mark.parametrize(
    ("entry", "form"),
    [
        ({"type": "text"}, "text"),
        ({"choices": ["a"]}, "text"),
        ({"type": "text", "many": True}, "questions"),
        ({"type": "markdown"}, "markdown"),
        ({"type": "file"}, "file"),
        ({"type": "Post", "many": True}, "rows"),
        ({"many": True, "fields": [{"name": "size", "type": "number"}]}, "rows"),
        ({"type": "number"}, ""),
        ({"type": "markdown", "many": True}, ""),
    ],
)
def test_an_ask_shows_a_value_in_the_form_of_its_type(entry, form, app):
    value = spec.Value.model_validate({"name": "one", **entry})

    assert value.get_asked_form(app.records_by_name) == form


def test_a_file_gives_its_workflows_and_instructions_by_their_ids(app):
    assert list(app.list_workflows()) == ["post_board.write_post", "post_board.sort_mail"]
    assert app.list_instructions() == {"post_board.draft": app.instructions[0]}
    assert app.instructions_by_name == {"draft": app.instructions[0]}
    workflow = read(WORKFLOW)
    assert workflow.list_workflows() == {"translate-a-post": workflow}
    assert list(workflow.list_instructions()) == ["translate-a-post.translate"]
    assert list(workflow.instructions_by_name) == ["translate"]
    # Only an agent answers an instruction.
    agent_step = read(AGENT_STEP)
    assert agent_step.list_instructions() == {"sum-up-a-post": agent_step}
    for manifest in (read(STEP), read(SERVICE), read(WATCHER.format(name="a-b"))):
        assert manifest.list_instructions() == {}
        assert manifest.list_workflows() == {}
        assert manifest.records_by_name == {}


def test_a_file_lists_the_names_that_can_be_a_service(app):
    named = app.list_named_services()

    assert {"gmail", "postcards", "letterbox", "slack", "github"} <= named
    # ``Post`` and ``Copy`` are records, and ``type`` in the arguments of a call is data.
    assert not named & {"Post", "Copy", "Campaign"}
    assert read(WATCHER.format(name="a-b")).list_named_services() == {"gmail", "markdown"}


def test_a_set_gives_the_files_of_each_kind_by_name(manifests):
    assert list(manifests.apps) == ["post_board"]
    assert list(manifests.steps) == ["push-a-post", "sum-up-a-post"]
    assert list(manifests.workflows) == ["translate-a-post", "share-a-post"]
    assert list(manifests.services) == ["mailgun"]
    # The first file of an event counts.
    [(event, watcher)] = manifests.watchers_by_event.items()
    assert (event, watcher.name) == ("gmail.email_received", "gmail-watch-inbox")
    assert list(manifests.list_workflows()) == [
        "post_board.write_post",
        "post_board.sort_mail",
        "translate-a-post",
        "share-a-post",
    ]


def test_a_set_finds_the_file_that_a_step_uses(app, manifests):
    used = [manifests.find_used(step) for step in app.workflows[0].steps]

    assert used == [None, None, None, None, manifests.steps["push-a-post"], read(WORKFLOW)]
    step = spec.WorkflowStep(name="one", uses="no-such-file")
    assert manifests.find_used(step) is None


def test_a_set_gives_the_outputs_of_a_step_with_those_of_its_file(app, manifests):
    steps = {step.name: step for step in app.workflows[0].steps}
    instructions = app.instructions_by_name

    def list_outputs(name):
        return names(manifests.list_step_outputs(steps[name], instructions))

    assert list_outputs("draft") == ["copies", "hook"]
    assert list_outputs("publish") == ["url", "log"]
    assert list_outputs("translate") == ["translation", "url", "summary", "words"]
    assert list_outputs("review") == []


def test_a_step_reads_what_the_steps_before_it_give(app, manifests):
    workflow = app.workflows[0]
    readable = manifests.list_readable_names(workflow, app.instructions_by_name)

    assert len(readable) == len(workflow.steps) + 1
    start = {"started_at", "since", "note", "state", "tone", "brief"}
    assert readable[0] == start
    assert readable[1] == start | {"copies", "hook"}
    assert readable[2] == start | {"copies", "hook", "answers"}
    assert readable[-1] - readable[-2] == {"translation", "summary", "words"}


def test_a_set_types_the_values_of_a_workflow_through_the_files_that_it_uses(app, manifests):
    workflow = app.workflows[0]
    givers = manifests.list_typed_values(workflow, app.records_by_name, app.instructions_by_name)

    # The fields come first. An output with only a name types nothing.
    assert names(givers) == [
        *names(app.records_by_name["Post"].fields),
        "hook",
        "url",
        "log",
        "translation",
        "url",
        "summary",
        "words",
    ]
    # Each output of a ``forEach`` step is a list with no limit of its own.
    called = givers[-4:]
    assert all(giver.many for giver in called)
    assert called[-1].max_items is None
    assert manifests.workflows["translate-a-post"].instructions[0].outputs[0].max_items == 3


def test_a_set_types_the_outputs_of_files_that_call_each_other(manifests):
    workflows = manifests.workflows
    outputs = manifests.list_typed_outputs(workflows["translate-a-post"])

    assert [(output.name, output.type) for output in outputs] == [
        ("translation", "text"),
        ("url", "text"),
        ("summary", "text"),
        ("words", "text"),
    ]
    outputs = manifests.list_typed_outputs(workflows["share-a-post"])
    assert [(output.name, output.many) for output in outputs] == [("url", False), ("words", True)]
    alone = ManifestSet({Path("one.yaml"): workflows["share-a-post"]})
    # Nothing types the output, so it stays as the file gives it.
    assert alone.list_typed_outputs(workflows["share-a-post"]) == workflows["share-a-post"].outputs


def test_a_set_gives_the_type_of_an_output_of_an_instruction(app, post, manifests):
    instruction = app.instructions[0]
    copies, hook = instruction.outputs

    assert manifests.get_output_declaration(app, instruction, hook) is hook
    assert (
        manifests.get_output_declaration(app, instruction, copies) is post.fields_by_name["copies"]
    )


def test_an_output_that_nothing_types_fails_inside_an_iterator_too(app, manifests):
    instruction = app.instructions[0]
    output = spec.Output(name="nothing")

    with pytest.raises(IndexError):
        list(
            map(
                lambda each: manifests.get_output_declaration(app, instruction, each),
                [output],
            )
        )


def test_a_set_reads_its_files_once_for_each_index(app, manifests):
    passes = []

    class CountedSet(ManifestSet):
        def values(self):
            passes.append(1)
            return super().values()

    counted = CountedSet(manifests)
    workflow = app.workflows[0]
    for _ in range(2):
        counted.list_readable_names(workflow, app.instructions_by_name)
    # The index of the Step files and the index of the Workflow files.
    assert len(passes) == 2

    for index in ("apps", "workflows", "steps", "services", "watchers_by_event"):
        assert getattr(counted, index) is getattr(counted, index)
    assert len(passes) == 5


def test_a_markdown_of_an_agent_is_no_text_answer(app, manifests):
    workflow = app.workflows[0]
    # A called Workflow file answers in its own run.
    answers = manifests.list_text_answers(workflow, app.instructions_by_name)
    assert answers == ["hook", "url", "log"]
    workflow = manifests.workflows["translate-a-post"]
    assert manifests.list_text_answers(workflow, workflow.instructions_by_name) == ["summary"]
