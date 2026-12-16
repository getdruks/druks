from druks.mcp.constants import DRUKS_SERVER_NAME

# A person's schedules fire through DBOS schedules with this name prefix, beside the
# schedules that workflows and tasks declare.
SCHEDULE_NAME_PREFIX = "schedule:"
SCHEDULE_HEADER = "X-Druks-Schedule"
SCHEDULE_ITEM_HEADER = "X-Druks-Schedule-Item"
SKIPPED_CALLS_EVENT = "skipped_calls"
# The state of a result whose call started no run.
SKIPPED_STATE = "skipped"
# The tool that does a task in words.
TASK_TOOL = "chat_run_task"
RUN_SCHEDULE_WORKFLOW = "druks.run_schedule"
# The name of the key a schedule calls its tool with.
SCHEDULE_KEY_NAME = f"{DRUKS_SERVER_NAME}.schedules"
