from dbos import DBOS, StepOptions

from druks.secrets.constants import REVOKE_GRANT_WORKFLOW

from .oauth import forget_revocation, post_revocation

# Eight attempts, 2 seconds apart at first and then twice as long each time. The waits
# add up to about four minutes, which outlasts a short outage of the provider.
_REVOKE_RETRIES: StepOptions = {
    "retries_allowed": True,
    "max_attempts": 8,
    "interval_seconds": 2.0,
}


@DBOS.workflow(name=REVOKE_GRANT_WORKFLOW)
async def revoke_grant_at_provider(grant_id: str) -> None:
    """End a revoked grant at its provider, after the revoke commits. The call runs
    again while the provider does not confirm, and the workflow fails when its attempts
    run out. In both cases the row then loses what it kept for the call."""
    try:
        await DBOS.run_step_async(_REVOKE_RETRIES, post_revocation, grant_id)
    finally:
        await DBOS.run_step_async(
            StepOptions(name="forget_revocation"), forget_revocation, grant_id
        )
