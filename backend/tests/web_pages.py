"""A web process that has the apps of an app server in its own process and its own database, so
that a test can compare its answers and its tools with what the app server gives. It reads JSON
from its input."""

import asyncio
import json
import sys

from dbos import DBOS
from druks.accounts.dependencies import current_account
from druks.api.dependencies import commit_before_response
from druks.api.errors import add_error_handlers
from druks.api.runs import router as runs_router
from druks.apps.routes import router as apps_router
from druks.chat.dependencies import current_conversation
from druks.events.routes import router as events_router
from druks.inbox.routes import router as inbox_router
from druks.user_settings.routes import router as settings_router
from druks.webhooks import router as webhooks_router
from fastapi import Depends, FastAPI

APPS = ("bulletin", "dials", "diary", "errands", "guests", "inbox", "probe", "tours")


def make_api() -> FastAPI:
    """The API of web with no app. Mount the apps on it."""
    api = FastAPI(dependencies=[Depends(commit_before_response, scope="function")])
    add_error_handlers(api)
    gate = [Depends(current_account), Depends(current_conversation)]
    for router in (inbox_router, runs_router, apps_router, events_router, settings_router):
        api.include_router(router, dependencies=gate)
    api.include_router(webhooks_router)
    return api


async def main(files: dict, rows_url: str, paths: list[str], headers: dict) -> dict:
    from druks.app_server.loader import load_files
    from druks.apps.loader import mount
    from druks.database import configure_session, create_engine_from_url
    from druks.durable.engine import configure_engine, get_dbos_client
    from druks.manifests.actions import get_workflow_routes
    from druks.mcp.server import create_mcp_app
    from druks.models import Base
    from druks.registry import app_registry, get_app
    from druks.settings import Settings, configure_settings
    from druks.testing import asgi_client
    from sqlalchemy import NullPool, insert, select
    from sqlalchemy.ext.asyncio import create_async_engine

    [identity_header] = headers
    settings = Settings(identity={"mode": "header", "header": identity_header})
    configure_settings(settings)
    load_files(files, [])
    # The app server leaves an app out that does not load.
    app_registry._items.pop("broken_import")
    url = settings.database_url.get_secret_value()

    # The rows of the apps are beside the runs here.
    tables = [
        table
        for table in Base.metadata.sorted_tables
        if table.name.startswith(tuple(f"{app}_" for app in APPS))
    ]
    core = create_engine_from_url(url)
    Base.metadata.create_all(core, tables=tables)
    with create_engine_from_url(rows_url).connect() as source, core.begin() as target:
        for table in reversed(tables):
            target.execute(table.delete())
        for table in tables:
            if rows := source.execute(select(table)).mappings().all():
                target.execute(insert(table), [dict(row) for row in rows])

    engine = create_async_engine(url, poolclass=NullPool)
    configure_engine(engine)
    configure_session(engine)
    # DBOS would run the workflows of the test here. Its client only reads them.
    DBOS.list_workflows_async = get_dbos_client().list_workflows_async
    api = make_api()
    for name in APPS:
        app = get_app(name)
        mount(api, app, app.discover())
    api.include_router(
        get_workflow_routes(),
        dependencies=[Depends(current_account), Depends(current_conversation)],
    )
    create_mcp_app(api)
    answers = []
    async with asgi_client(api) as client:
        for path in paths:
            answer = await client.get(path, headers=headers)
            answers.append([answer.status_code, answer.json()])
    return {
        "answers": answers,
        "openapi": api.openapi(),
        "commands": api.state.chat_commands,
        "tools": api.state.tool_parameters,
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(**json.load(sys.stdin)))))
