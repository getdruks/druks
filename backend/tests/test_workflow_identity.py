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
from druks.registry import get_app_name, get_workflow, iter_workflows, workflow_registry
from druks.sandbox import Sandbox
from druks.testing import run_workflow
from druks.workflows import Gate, Workflow, _log_run_event, step, task
from druks_field_notes.models import Note
from pydantic import BaseModel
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


def _base(**attrs):
    # No app has the module of the base: only a workflow belongs to an app.
    return type("Shared", (Workflow,), {"__module__": "nowhere.shared", "abstract": True, **attrs})


async def _fetch(self) -> str:
    return self.kind


def _subclass(name: str, *bases: type, **attrs):
    return type(name, bases, {"__module__": "alpha_pkg.workflows", **attrs})


def test_an_abstract_base_is_no_workflow():
    _app("alpha", "alpha_pkg")
    entries = set(_get_or_create_dbos_registry().workflow_info_map)
    workflows = iter_workflows()

    # It can declare steps and no body.
    base = _base(fetch=step(_fetch), every="0 3 * * *")

    assert (base.kind, base.app) == ("", None)
    assert iter_workflows() == workflows
    assert set(_get_or_create_dbos_registry().workflow_info_map) == entries


async def test_each_subclass_of_an_abstract_base_is_a_workflow_with_its_body(druks_db):
    _app("alpha", "alpha_pkg")

    async def run(self, page: str) -> str:
        return f"{self.kind}:{page}"

    base = _base(run=run)
    # The body comes through a second abstract base too.
    again = _subclass("Again", base, abstract=True)
    daily, weekly = _subclass("Daily", base), _subclass("Weekly", again, kind="week")

    assert get_workflow("alpha.daily") is daily
    assert get_workflow("alpha.week") is weekly
    assert not get_workflow("alpha.again")
    assert (base.abstract, again.abstract, daily.abstract) == (True, True, False)
    assert await run_workflow(daily, page="a") == "alpha.daily:a"
    assert await run_workflow(weekly, page="b") == "alpha.week:b"


def test_a_workflow_has_what_its_abstract_base_declares():
    _app("alpha", "alpha_pkg")

    class Pages(BaseModel):
        page: str

    async def run_multistep(self, **inputs) -> None: ...

    base = _base(
        run_multistep=run_multistep,
        _run_input_model=Pages,
        every="0 3 * * *",
        sandbox=Sandbox(setup="setup.sh"),
    )
    daily = _subclass("Daily", base)

    assert daily._run_input_model is Pages
    assert daily in [workflow for workflow, _ in _workflow_schedules]
    # The setup script is beside the module that names it.
    assert daily.sandbox == Sandbox(setup="setup.sh", install_toolchain=True)
    assert daily.sandbox.module == "nowhere.shared"


def test_the_sandbox_of_an_abstract_base_cannot_be_none():
    _app("alpha", "alpha_pkg")

    with pytest.raises(WorkflowError, match="sandbox is None"):
        _subclass("Daily", _base(sandbox=None))


def test_an_abstract_base_sets_no_kind():
    # Two subclasses cannot have one kind.
    with pytest.raises(WorkflowError, match="sets both abstract and kind"):
        _base(kind="shared")


def test_only_a_workflow_is_an_abstract_base():
    _app("alpha", "alpha_pkg")

    async def run(self) -> None: ...

    measured = type("Measured", (), {"abstract": True, "measure": step(_fetch)})

    # A step of a class that is not a workflow is a plain call.
    assert _subclass("Daily", measured, Workflow, run=run).measure is _fetch


def test_a_workflow_that_no_app_owns_can_have_an_abstract_base(registered_apps):
    async def run(self) -> None: ...

    flow = type("nightly-sweep", (_base(run=run, app=None),), {"kind": "nightly-sweep"})

    assert workflow_registry.get("nightly-sweep") is flow
    assert not flow.app


def test_a_workflow_and_its_abstract_base_define_one_body():
    _app("alpha", "alpha_pkg")

    async def body(self) -> None: ...

    with pytest.raises(WorkflowError, match="defines both"):
        _subclass("Daily", _base(run_multistep=body), run=body)


def test_a_workflow_keeps_the_body_of_its_abstract_base_to_itself():
    # As with a workflow that has no abstract base: its steps have its kind, so a subclass
    # brings a body of its own.
    _app("alpha", "alpha_pkg")

    async def run_multistep(self) -> None: ...

    daily = _subclass("Daily", _base(run_multistep=run_multistep))

    with pytest.raises(WorkflowError, match="defines neither"):
        _subclass("Weekly", daily)


def test_an_override_of_a_step_of_an_abstract_base_must_be_a_step():
    # The body of the base still calls it, and a replay would run it again.
    _app("alpha", "alpha_pkg")

    async def run_multistep(self) -> None:
        await self.fetch()

    async def fetch(self) -> None: ...

    base = _base(run_multistep=run_multistep, fetch=step(_fetch))

    with pytest.raises(WorkflowError, match=r"Daily\.fetch\(\) overrides a step"):
        _subclass("Daily", base, fetch=fetch)
    with pytest.raises(WorkflowError, match=r"Again\.fetch\(\) overrides a step"):
        _subclass("Again", base, abstract=True, fetch=fetch)
    # Druks wraps no step of a class that is not a workflow, also when it has the stamp.
    local = type("Local", (), {"fetch": step(fetch)})
    with pytest.raises(WorkflowError, match=r"Local\.fetch\(\) overrides .* step of Daily"):
        _subclass("Daily", local, base)
    assert _subclass("Daily", local, base, fetch=step(fetch)).fetch.__wrapped__ is fetch


def test_a_workflow_can_have_a_step_named_abstract():
    _app("alpha", "alpha_pkg")

    async def run_multistep(self) -> None: ...

    async def abstract(self) -> None: ...

    flow = _subclass("Paper", Workflow, run_multistep=run_multistep, abstract=step(abstract))

    assert get_workflow("alpha.paper") is flow
    assert flow.abstract.__wrapped__ is abstract
