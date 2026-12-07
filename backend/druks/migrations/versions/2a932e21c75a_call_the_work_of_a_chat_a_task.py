"""The work that a person gives a chat's agent is a task. The tool chat_run_instruction
becomes chat_run_task. Its argument instruction becomes task. The workflow and the
instruction chat.run_instruction become chat.run_task. The stored names follow them."""

import base64
import pickle

import sqlalchemy as sa
from alembic import op

revision = "2a932e21c75a"
down_revision = "7911e4f17272"
branch_labels = None
depends_on = None

# The shared settings of an instruction, each keyed as "<setting>:<instruction id>".
_SETTINGS = ("agent_harness", "agent_model", "agent_billing", "agent_effort", "agent_timeout")


def _execute(statement: str, **params: object) -> None:
    op.get_bind().execute(sa.text(statement), params)


def _rename(old: str, new: str) -> None:
    """Move the chat's task from the word ``old`` to the word ``new``: the workflow and
    instruction ``chat.run_<word>``, the tool ``chat_run_<word>``, and its argument."""
    old_id, new_id = f"chat.run_{old}", f"chat.run_{new}"
    old_tool, new_tool = f"chat_run_{old}", f"chat_run_{new}"
    _execute("UPDATE durable_runs SET kind = :new WHERE kind = :old", old=old_id, new=new_id)
    _execute("UPDATE agent_calls SET agent = :new WHERE agent = :old", old=old_id, new=new_id)
    for setting in _SETTINGS:
        _execute(
            "UPDATE settings_overrides SET key = :new WHERE key = :old",
            old=f"{setting}:{old_id}",
            new=f"{setting}:{new_id}",
        )
    _execute(
        "UPDATE schedules SET arguments = (arguments - CAST(:old AS text)) "
        "|| jsonb_build_object(CAST(:new AS text), arguments -> CAST(:old AS text)) "
        "WHERE tool = :tool AND arguments ? CAST(:old AS text)",
        old=old,
        new=new,
        tool=old_tool,
    )
    _execute("UPDATE schedules SET tool = :new WHERE tool = :old", old=old_tool, new=new_tool)
    bind = op.get_bind()
    # A fresh install migrates before DBOS creates its schema.
    if bind.scalar(sa.text("SELECT to_regclass('dbos.workflow_status')")):
        # DBOS pickles the arguments of a run: the subject, then the input of run(). It
        # keeps them in workflow_input. Before it had that table, it kept them in
        # workflow_status.
        tables = ["workflow_status"]
        if bind.scalar(sa.text("SELECT to_regclass('dbos.workflow_input')")):
            tables.append("workflow_input")
        for table in tables:
            for workflow_id, inputs in bind.execute(
                sa.text(
                    f"SELECT workflow_uuid, inputs FROM dbos.{table} WHERE inputs IS NOT NULL "
                    "AND workflow_uuid IN "
                    "(SELECT workflow_uuid FROM dbos.workflow_status WHERE name = :name)"
                ),
                {"name": old_id},
            ).all():
                arguments = pickle.loads(base64.b64decode(inputs))
                input_ = arguments["args"][1]
                input_[new] = input_.pop(old)
                _execute(
                    f"UPDATE dbos.{table} SET inputs = :inputs WHERE workflow_uuid = :id",
                    inputs=base64.b64encode(pickle.dumps(arguments)).decode(),
                    id=workflow_id,
                )
        # DBOS finds a run's workflow by its name. A replay or a retry checks each recorded
        # step against the name that the code gives it. A step's name starts with the kind.
        # The name of an agent step also holds the instruction's id.
        _execute(
            "UPDATE dbos.workflow_status SET name = :new WHERE name = :old", old=old_id, new=new_id
        )
        _execute(
            "UPDATE dbos.operation_outputs SET function_name = replace(function_name, :old, :new) "
            "WHERE strpos(function_name, :old) > 0",
            old=old_id,
            new=new_id,
        )


def upgrade() -> None:
    _rename("instruction", "task")


def downgrade() -> None:
    _rename("task", "instruction")
