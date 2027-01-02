from fastapi import APIRouter, Depends

from druks.accounts.dependencies import current_account
from druks.accounts.models import Account
from druks.api.dependencies import SessionDep
from druks.catalog import Catalog

from .schemas import AppResponse, Operation, PageEntry

router = APIRouter(prefix="/api/apps", tags=["apps"])


@router.get("", response_model=list[AppResponse], response_model_by_alias=True)
async def list_apps(
    session: SessionDep, account: Account = Depends(current_account)
) -> list[AppResponse]:
    catalog = await Catalog.current(session)
    roster = []
    for app in await account.list_usable_apps():
        tabs = [catalog.pages[f"{app.name}.{name}"] for name in app.navigation]
        roster.append(
            AppResponse(
                name=app.name,
                icon=app.icon,
                description=app.description,
                builtin=app.builtin,
                subject_types=[subject.subject_type for subject in catalog.subjects_of(app.name)],
                has_frontend=app.has_frontend,
                has_app_file=app.has_app_file,
                navigation=[(f"/{app.name}{page.route}".rstrip("/"), page.label) for page in tabs],
                pages=[
                    PageEntry(
                        name=page.name,
                        label=page.label,
                        path=f"/{app.name}{page.route}".rstrip("/"),
                        parent=page.parent or "",
                        order=page.order,
                        subject_type=page.subject_type or "",
                    )
                    for page in catalog.pages_of(app.name)
                ],
                operations=[
                    Operation.model_validate(operation, from_attributes=True)
                    for operation in catalog.operations.values()
                    if operation.app == app.name and operation.method != "GET"
                ],
            )
        )
    return roster
