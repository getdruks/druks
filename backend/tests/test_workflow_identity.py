import pytest
from dbos._dbos import _get_or_create_dbos_registry
from druks.accounts.models import Account
from druks.apps import App
from druks.core.tasks import refresh_tokens
from druks.durable.engine import _workflow_schedules
from druks.durable.enums import RunState
from druks.durable.exceptions import WorkflowError
from druks.durable.models import Run
from druks.durable.schemas import get_display_label
from druks.events.models import Event
from druks.registry import get_app_name, get_workflow
from druks.sandbox import Sandbox
from druks.workflows import Gate, Workflow, _log_run_event, register_workflows, step, task
from druks_field_notes.models import Note
from sqlalchemy import select

# Every test here defines app classes. The fixture keeps them out of the rest of the suite.
pytestmark = pytest.mark.usefixtures("declared_apps")


def _app(name: str, package: str) -> type[App]:
    return type(name.title(), (App,), {"name": name, "package": package})


def _workflow(name: str, module: str, **attrs):
    async def run(self) -> None: ...

    return type(name, (Workflow,), {"__module__": module, "run": run, **attrs})


def test_a_gate_without_a_pinned_name_raises():
    # The name is the durable identity of the gate. It names the recv channel and the
    # gate of the parked run. A class rename must keep it. Druks refuses to derive it.
    with pytest.raises(WorkflowError, match="must pin"):

        class Anonymous(Gate):
            action: str = ""


def test_a_package_belongs_to_one_app():
    _app("alpha", "alpha_pkg")
    _app("alpha", "alpha_pkg")
    with pytest.raises(ValueError, match="already belongs"):
        _app("beta", "alpha_pkg")


def test_overlapping_ownership_across_owners_is_rejected():
    _app("alpha", "alpha_pkg")
    with pytest.raises(ValueError, match="overlaps"):
        _app("beta", "alpha_pkg.nested")


def test_resolution_matches_package_boundaries():
    _app("alpha", "alpha_pkg")
    assert get_app_name("alpha_pkg.workflows") == "alpha"
    with pytest.raises(LookupError):
        get_app_name("alpha_pkg_sibling.workflows")


def _task_in(module: str, body, name: str | None = None):
    body.__module__ = module
    if name:
        body.__name__ = name
    return task(body)


def test_duplicate_task_name_is_rejected():
    # DBOS only warns on a duplicate durable name and lets the last registration win.
    # An enqueue of one task then silently runs the body of the other.
    _app("collide", "collide_pkg")

    async def clash() -> None: ...

    _task_in("collide_pkg.tasks", clash)

    async def other() -> None: ...

    with pytest.raises(WorkflowError, match="durable identity"):
        _task_in("collide_pkg.nested.tasks", other, name="clash")


def test_a_task_cannot_take_the_name_of_a_declared_workflow():
    _app("collide", "collide_pkg")
    _workflow("Digest", "collide_pkg.workflows")

    async def digest() -> None: ...

    with pytest.raises(WorkflowError, match="durable identity"):
        _task_in("collide_pkg.tasks", digest)


def _dbos_names(app: str) -> set[str]:
    names = _get_or_create_dbos_registry().workflow_info_map
    return {name for name in names if name.startswith(f"{app}.")}


def test_dbos_learns_a_workflow_when_druks_registers_it():
    _app("ledger", "ledger_pkg")
    sweep = _workflow("Sweep", "ledger_pkg.workflows", every="0 6 * * *")
    assert not _dbos_names("ledger")

    register_workflows()
    assert _dbos_names("ledger") == {"ledger.sweep", "ledger.sweep.scheduled"}

    # A second call takes the new subclass, and adds no second schedule for its parent.
    type("DeepSweep", (sweep,), {"__module__": "ledger_pkg.workflows", "run": sweep.run})
    register_workflows()
    assert {"ledger.deep_sweep", "ledger.deep_sweep.scheduled"} < _dbos_names("ledger")
    assert [workflow for workflow, _ in _workflow_schedules].count(sweep) == 1


def test_task_input_is_typed():
    # The signature is the wire contract. Enqueue validates against it and dumps to
    # JSON. A parameter without a type has no wire shape.
    _app("untyped", "untyped_pkg")

    async def send(recipient) -> None: ...  # noqa: ANN001

    with pytest.raises(WorkflowError, match="needs a type"):
        _task_in("untyped_pkg.tasks", send)


def test_a_workflow_outside_every_app_fails_at_class_definition():
    # A workflow belongs to the app that owns its module. One with no app has no kind.
    with pytest.raises(WorkflowError, match="outside every app package"):
        _workflow("Orphan", "nowhere.workflows")


def test_a_workflow_sandbox_that_names_a_machine_fails_at_class_definition():
    # The box of an agent runs on the default machine for every workflow. Only a rig names
    # a machine.
    _app("machined", "machined_pkg")

    with pytest.raises(WorkflowError, match="names the machine 'big'"):
        _workflow("Big", "machined_pkg.workflows", sandbox=Sandbox(setup="setup.sh", machine="big"))


def test_a_workflow_sandbox_runs_the_toolchain_before_its_setup():
    _app("built", "built_pkg")

    built = _workflow("Built", "built_pkg.workflows", sandbox=Sandbox(setup="setup.sh"))

    assert built.sandbox == Sandbox(setup="setup.sh", install_toolchain=True)
    assert built.sandbox.module == "built_pkg.workflows"


def test_a_workflow_without_a_sandbox_fails_at_class_definition():
    _app("boxless", "boxless_pkg")

    with pytest.raises(WorkflowError, match="sandbox is None"):
        _workflow("Boxless", "boxless_pkg.workflows", sandbox=None)


def test_declaring_app_namespaces_the_kind():
    _app("alpha", "alpha_pkg")
    _app("beta", "beta_pkg")

    alpha = _workflow("Summarize", "alpha_pkg.workflows")
    beta = _workflow("Summarize", "beta_pkg.workflows")

    # Two apps can share a local workflow name without colliding on kind.
    assert (alpha.app, alpha.kind) == ("alpha", "alpha.summarize")
    assert (beta.app, beta.kind) == ("beta", "beta.summarize")


def test_explicit_kind_is_a_local_suffix():
    _app("alpha", "alpha_pkg")
    digest = _workflow("Summarize", "alpha_pkg.workflows", kind="digest")
    assert digest.kind == "alpha.digest"


def test_dotted_explicit_kind_is_rejected():
    _app("alpha", "alpha_pkg")
    with pytest.raises(WorkflowError, match="local name"):
        _workflow("Summarize", "alpha_pkg.workflows", kind="alpha.digest")


def test_in_tree_identities_are_stable():
    # These are durable DBOS names. The test pins them byte for byte.
    assert get_workflow("software_factory.build")
    assert get_workflow("software_factory.profile")
    assert refresh_tokens.name == "core.refresh_tokens"


def test_steps_capture_the_namespaced_kind():
    # _wrap_steps closes over cls.kind after the namespace lands. The durable step
    # names then carry the final kind, which is the replay identity.
    _app("alpha", "alpha_pkg")

    async def run_multistep(self) -> None:
        await self.ping()

    @step
    async def ping(self) -> None: ...

    flow = type(
        "Pinger",
        (Workflow,),
        {"__module__": "alpha_pkg.workflows", "run_multistep": run_multistep, "ping": ping},
    )

    captured = [cell.cell_contents for cell in flow.ping.__closure__]
    assert "alpha.pinger" in captured


async def test_lifecycle_event_stamps_the_declaring_app(druks_db):
    # The registry derives the app of the event from the kind of the run. The app is
    # never an argument or a stored copy on the run.
    _app("alpha", "alpha_pkg")
    flow = _workflow("Beacon", "alpha_pkg.workflows")
    run = Run(
        id="wf-identity-1",
        kind=flow.kind,
        account_id=(await Account.get_or_create(druks_db, "op@example.com")).id,
    )
    druks_db.add(run)
    await druks_db.flush()

    payload = await _log_run_event(
        druks_db, run, RunState.FINISHED, {"type": "note", "id": 1}, None, None
    )

    event = (await druks_db.scalars(select(Event).filter_by(type="workflow.finished"))).one()
    assert payload["run"] == run.id
    assert event.app == "alpha"


def test_display_label_reads_the_local_kind():
    assert get_display_label("field_notes.summarize") == "Summarize"


async def test_a_declared_subject_answers_off_the_workflow_and_off_a_run():
    # One word gives two answers. The workflow says what kind of thing its runs are
    # about. A run of it says which one.
    _app("alpha", "alpha_pkg")
    flow = _workflow("Sweep", "alpha_pkg.workflows", subject=Note)

    assert flow.subject is Note
    assert not await flow().subject  # a run with no subject has none to resolve


def test_a_workflow_about_nothing_says_so_by_silence():
    _app("alpha", "alpha_pkg")
    assert not _workflow("Sweep", "alpha_pkg.workflows").subject


@pytest.mark.parametrize("declared", ["note", None])
def test_a_subject_that_is_not_a_subject_class_is_rejected(declared):
    # The cases include ``subject = None``. Written out, it shadows the declaration with
    # a permanent None. A workflow about nothing writes nothing.
    _app("alpha", "alpha_pkg")
    with pytest.raises(WorkflowError, match="must be a Subject or StoredSubject"):
        _workflow("Sweep", "alpha_pkg.workflows", subject=declared)
