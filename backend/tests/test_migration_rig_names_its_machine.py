import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from druks.contrib.software_factory.models import Project, ProjectRepo
from druks.db import db_session

# Data-only, so it runs inside the suite's rolled-back transaction against the
# current schema.
_MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "druks"
    / "migrations"
    / "versions"
    / "ee87e0a546bd_rig_names_its_machine.py"
)


async def _apply(druks_db, step) -> None:
    def run(connection) -> None:
        with Operations.context(MigrationContext.configure(connection)):
            step()

    await druks_db.flush()
    await (await druks_db.connection()).run_sync(run)


async def test_the_rig_of_each_repo_loses_its_size_and_keeps_the_rest(druks_db):
    project = await Project.create(name="Acme")
    sized = await ProjectRepo.create(project_id=project.id, full_name="acme/sized")
    rig = {"setup": "setup.sh", "script": "true", "env": {"A": "1"}}
    await sized.set_profile(baseline={}, effective={"rig": {**rig, "cpu": 8, "memory_gb": 16}})
    rigless = await ProjectRepo.create(project_id=project.id, full_name="acme/rigless")
    await rigless.set_profile(baseline={}, effective={"stack_summary": "A CLI."})
    unprofiled = await ProjectRepo.create(project_id=project.id, full_name="acme/unprofiled")
    spec = importlib.util.spec_from_file_location("rig_names_its_machine", _MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    await _apply(druks_db, migration.upgrade)

    for repo in (sized, rigless, unprofiled):
        await db_session().refresh(repo)
    assert sized.profile == {"baseline": {}, "effective": {"rig": rig}}
    assert rigless.profile == {"baseline": {}, "effective": {"stack_summary": "A CLI."}}
    assert unprofiled.profile == {}

    # The code before reads a rig with no machine.
    await sized.set_profile(baseline={}, effective={"rig": {**rig, "machine": "big"}})
    await _apply(druks_db, migration.downgrade)

    await db_session().refresh(sized)
    assert sized.profile == {"baseline": {}, "effective": {"rig": rig}}
