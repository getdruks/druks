from fastapi import APIRouter, Depends

from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.api.schemas import OpenSubjectResponse, OpenSubjectsResponse, OpenWorkflowResponse
from druks.catalog import Catalog
from druks.durable.enums import RunState
from druks.durable.models import Run

_WORKFLOW_ROWS = 50
_FAILURE_TAIL_BYTES = 512

router = APIRouter(prefix="/api", tags=["agent"])


@router.get(
    "/open-subjects",
    operation_id="list_open_subjects",
    response_model=OpenSubjectsResponse,
    response_model_by_alias=True,
)
async def list_open_subjects(
    session: SessionDep, account: Account = Depends(current_account)
) -> OpenSubjectsResponse:
    """Every subject with open work — each nesting its open workflows, the
    newest run of one kind that is scheduled, running, parked, or failed.
    At most 50 workflows."""
    open_subjects = Run.get_open_subjects(
        await Catalog.current(session),
        workflows=await account.list_usable_workflows(),
        account=account,
    )
    rows = (await session.execute(open_subjects.limit(_WORKFLOW_ROWS))).all()
    grouped = {}
    for row in rows:
        identity = (row.subject_app, row.subject_type, row.subject_id)
        grouped.setdefault(identity, []).append(row)
    subjects = []
    for (subject_app, subject_type, subject_id), workflow_rows in grouped.items():
        workflows = []
        for row in workflow_rows:
            failure = row.failure
            if failure:
                failure = failure.encode()[-_FAILURE_TAIL_BYTES:].decode(errors="ignore")
            workflows.append(
                OpenWorkflowResponse(
                    app=row.kind.partition(".")[0],
                    state=RunState(row.state),
                    run=row.run_id,
                    latest_agent_call=row.latest_call_id,
                    failure=failure,
                    created_at=row.created_at,
                )
            )
        newest = workflow_rows[0]
        subjects.append(
            OpenSubjectResponse(
                subject_app=subject_app,
                subject_type=subject_type,
                subject_id=subject_id,
                subject_key=newest.subject_key,
                workflows=workflows,
            )
        )
    return OpenSubjectsResponse(subjects=subjects)
