from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import Row

from druks.accounts.dependencies import current_admin_account, current_session_account
from druks.api.dependencies import SessionDep
from druks.registry import get_app
from druks.secrets.models import VaultSecret
from druks.teams.dependencies import require_named_app_access

from .channel import McpChannel
from .schemas import McpConnectionResponse, McpCostResponse
from .services import Mcp

router = APIRouter(prefix="/services/mcp", dependencies=[Depends(current_session_account)])


@router.get(
    "/connections",
    response_model=list[McpConnectionResponse],
    response_model_by_alias=True,
    dependencies=[Depends(require_named_app_access)],
)
async def list_connections(session: SessionDep, app: str) -> list[VaultSecret]:
    if connection := await Mcp.get_for_app(session, app):
        return [connection]
    return []


@router.post(
    "/connections",
    status_code=201,
    response_model=McpConnectionResponse,
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def connect_app(session: SessionDep, app: Annotated[str, Body(embed=True)]) -> VaultSecret:
    try:
        installed_app = get_app(app)
    except KeyError as error:
        raise HTTPException(404, f"Druks has no app {app!r}. Select an installed app.") from error
    return await Mcp.link(session, installed_app)


@router.delete(
    "/connections/{connection_id}", status_code=204, dependencies=[Depends(current_admin_account)]
)
async def remove_connection(session: SessionDep, connection_id: str) -> None:
    """Revoke the app's MCP connection. Its conversations stay."""
    if connection := await Mcp.get_connection(session, connection_id):
        await connection.revoke("user")
        return
    raise HTTPException(404, "The MCP connection does not exist. Select the app's connection.")


@router.get(
    "/costs",
    response_model=list[McpCostResponse],
    response_model_by_alias=True,
    dependencies=[Depends(current_admin_account)],
)
async def list_costs(session: SessionDep) -> list[Row]:
    return await McpChannel.list_costs(session)
