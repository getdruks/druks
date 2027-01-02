from datetime import datetime

from dbos import WorkflowSerializationFormat

from druks.durable import engine
from druks.models import Base


async def set_run_phase(
    phase: str | None, *, ends_at: datetime | None = None, model: str | None = None
) -> None:
    # The live infra/agent phase, a DBOS event that each phase overwrites. None ends the
    # last phase. Portable JSON, not DBOS's default pickle, lets SQL read it with the run
    # (Run.phase). A chat or browser box provisions outside a run: nothing shows its phase.
    # A wait for a usage limit gives the model of the limit, and keeps when it began. Only a
    # step gives a model: in the workflow body each event is a checkpoint, and a new one
    # breaks the replay of a run that already waits.
    if engine.get_workflow_id():
        facts = {"phase": phase}
        if ends_at:
            facts["phase_ends_at"] = ends_at
        if model:
            facts["phase_model"] = model
            facts["phase_started_at"] = Base.utc_now()
        for key, value in facts.items():
            await engine.set_event(
                key, value, serialization_type=WorkflowSerializationFormat.PORTABLE
            )


async def get_run_phase(run_id: str) -> str | None:
    return await engine.get_event(run_id, "phase")
