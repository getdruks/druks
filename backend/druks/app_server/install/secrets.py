"""The secrets of an app server, and the route that gives them to the app server. Druks derives each
one from the secrets key, so it stores none."""

import base64
import hmac

from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Connection, make_url, text

from druks.api.dependencies import SessionDep
from druks.app_server.exceptions import AppsDatabaseError
from druks.settings import Settings, get_settings

from . import database

# A change of a label changes the value of each installation.
_TOKEN_LABEL = "druks-app-server-token-v1"
_SIGNING_LABEL = "druks-app-server-signing-v1"
_ENCRYPTION_LABEL = b"druks-app-server-encryption-v1"
_INSTALL_LABEL = b"druks-apps-install-v1"

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")

# The bearer of an app server is the one credential here. Dashboard cookies, personal access tokens,
# and the edge identity get no secrets.
_bearer_scheme = HTTPBearer(auto_error=False, scheme_name="appServer")

router = APIRouter(prefix="/api/app-server", tags=["apps"])


def get_app_server_token(settings: Settings, app_server_id: str) -> str:
    """The bearer of the app server ``app_server_id``, an id with no dot."""
    label = f"{_TOKEN_LABEL}:{app_server_id}".encode()
    return f"{app_server_id}.{database.derive_secret(settings, label)}"


def get_app_server_secret(settings: Settings, app_server_id: str) -> str:
    """The secret that signs each message between core and the app server ``app_server_id``."""
    return database.derive_secret(settings, f"{_SIGNING_LABEL}:{app_server_id}".encode())


def get_install_token(settings: Settings) -> str:
    """The bearer of ``druks apps install``. Each process of the installation derives it,
    and no other caller can."""
    return database.derive_secret(settings, _INSTALL_LABEL)


def get_app_server_encryption_keys(settings: Settings) -> str:
    """The keys of the encrypted columns of each app server, in the format of ``secrets_key``: one
    for each key there, in the same order, so a rotation keeps the old columns readable."""
    return ",".join(
        base64.b64encode(
            HKDF(algorithm=SHA256(), length=32, salt=None, info=_ENCRYPTION_LABEL).derive(
                base64.b64decode(key)
            )
        ).decode()
        for key in settings.secrets_key.get_secret_value().split(",")
    )


def get_app_server_login_url(settings: Settings) -> str:
    """The address of the apps database as an app server dials it, with the login of the app
    server."""
    url = make_url(settings.apps_database_url.get_secret_value())
    if url.host in _LOOPBACK_HOSTS and settings.apps_database_host:
        url = url.set(host=settings.apps_database_host)
    url = url.set(
        username=database.get_app_server_login_name(url.database),
        password=database.get_app_server_password(settings),
    )
    return url.render_as_string(hide_password=False)


def let_app_server_open_database(connection: Connection, settings: Settings) -> None:
    """Let the app server open the apps database with the password of these settings, or say what a
    person must do first. ``connection`` is one of the login of core."""
    name = make_url(settings.apps_database_url.get_secret_value()).database
    login = database.get_app_server_login_name(name)
    if not connection.scalar(
        text(
            "SELECT 1 FROM pg_database, pg_roles"
            " WHERE datname = :database AND pg_get_userbyid(datdba) = current_user"
            " AND rolname = :login"
        ),
        {"database": name, "login": login},
    ):
        raise AppsDatabaseError(
            f"Druks has no apps database {name} with the login {login}. Run the installer "
            "again. It makes them, or its log gives the SQL that an administrator must run."
        )
    # web sets the password at its start too. An administrator can give the right later.
    if not database.set_app_server_password(connection, settings):
        core = connection.scalar(text("SELECT current_user"))
        raise AppsDatabaseError(
            f"The login of Druks cannot set the password of {login}. Run this SQL as an "
            f'administrator of the server: ALTER ROLE "{core}" CREATEROLE; '
            f'GRANT "{login}" TO "{core}" WITH ADMIN OPTION;'
        )


@router.get("/secrets", include_in_schema=False)
async def get_secrets(
    session: SessionDep, bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme)
) -> JSONResponse:
    """The secrets of the app server that asks, by the names of its settings. A 403 gives no reason.
    A 409 says why no app server can use the apps database."""
    settings = get_settings()
    token = bearer.credentials if bearer else ""
    app_server_id, _, _ = token.partition(".")
    if not hmac.compare_digest(
        token.encode(), get_app_server_token(settings, app_server_id).encode()
    ):
        raise HTTPException(status_code=403)
    try:
        await (await session.connection()).run_sync(let_app_server_open_database, settings)
    except AppsDatabaseError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return JSONResponse(
        {
            "app_server_secret": get_app_server_secret(settings, app_server_id),
            "database_url": get_app_server_login_url(settings),
            "secrets_key": get_app_server_encryption_keys(settings),
        },
        headers={"Cache-Control": "no-store"},
    )
