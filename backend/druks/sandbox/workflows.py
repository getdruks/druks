from dbos import DBOS, StepOptions

from .client import sandbox_client
from .constants import REFRESH_SANDBOX_SECRETS_WORKFLOW

# Eight attempts, 2 seconds apart at first and then twice as long each time. The waits
# add up to about four minutes, which outlasts a Drukbox restart.
_REFRESH_RETRIES: StepOptions = {
    "retries_allowed": True,
    "max_attempts": 8,
    "interval_seconds": 2.0,
}


@DBOS.workflow(name=REFRESH_SANDBOX_SECRETS_WORKFLOW)
async def refresh_sandbox_secrets(secret_id: str) -> None:
    """Refresh a vault row's secret in the live sandboxes that hold an older value,
    after a change to the row commits. The step runs again while a sandbox is still stale.
    The workflow fails when its attempts run out."""
    await DBOS.run_step_async(_REFRESH_RETRIES, sandbox_client.refresh_sandbox_secrets, secret_id)
