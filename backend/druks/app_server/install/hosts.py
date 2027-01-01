"""The app server as a host of Drukbox that runs a service."""

from datetime import UTC, datetime, timedelta

import drukbox_sdk

from druks.app_server.constants import SECRETS_HOST
from druks.settings import Settings

from . import secrets

# The port of ``druks apps serve`` in the container. Drukbox publishes it on an address of
# the machine of web.
PORT = 8100
# Longer than an install takes until it keeps its app server.
_INSTALL_LEASE = timedelta(minutes=30)
# Drukbox makes no host permanent after its start.
_KEEP_LEASE = timedelta(days=365 * 100)


def _make_drukbox_api(settings: Settings) -> drukbox_sdk.SandboxAPI:
    return drukbox_sdk.SandboxAPI(
        base_url=settings.sandbox.service_url,
        token=settings.sandbox.service_token.get_secret_value(),
        timeout=settings.sandbox.timeout,
    )


async def start_app_server(settings: Settings, app_server_id: str, release: str) -> dict:
    """Ask Drukbox for an app server that serves ``release``, and return its address and its host.
    The app server holds no secret: its bearer is a placeholder, and it asks web for its values
    through the secrets proxy at its start.

    Drukbox deletes the host after ``_INSTALL_LEASE``, unless ``keep_app_server`` keeps it. Drukbox
    can finish a host after web stopped and nobody waits for it."""
    command = ["druks", "apps", "serve", "--port", str(PORT), "--release", release]
    api = _make_drukbox_api(settings)
    try:
        host = await api.create_host(
            image=settings.app_server_image,
            # Only this provider offers a host that runs a service.
            provider="docker",
            expires_at=datetime.now(UTC) + _INSTALL_LEASE,
            idempotency_key=app_server_id,
            # A sign-in that a person makes later gets its placeholder then.
            accepts_secrets=True,
            secrets={
                "druks-app-server": drukbox_sdk.Secret(
                    value=secrets.get_app_server_token(settings, app_server_id),
                    host=SECRETS_HOST,
                    auth_variable="DRUKS_APP_SERVER_TOKEN",
                )
            },
            # The image has its data directory for web, and the app server keeps nothing.
            env={"DRUKS_DATA_DIR": "/tmp/druks"},  # noqa: S108
            service=drukbox_sdk.Service(
                # Drukbox publishes the port on one address of the machine.
                command=[*command, "--host", "0.0.0.0"],  # noqa: S104
                port=PORT,
                health_path="/_druks/health",
            ),
        )
        try:
            service = await api.get_service(host.id)
        except BaseException:
            # No install knows this host, so nothing would delete it later.
            await api.delete_host(host.id)
            raise
    finally:
        await api.aclose()
    return {"url": f"http://{service.http_host}:{service.http_port}", "host_id": str(host.id)}


async def keep_app_server(settings: Settings, app_server: dict) -> None:
    """Keep the host of ``app_server`` until ``stop_app_server`` deletes it."""
    api = _make_drukbox_api(settings)
    try:
        await api.renew_host(app_server["host_id"], expires_at=datetime.now(UTC) + _KEEP_LEASE)
    finally:
        await api.aclose()


async def stop_app_server(settings: Settings, app_server: dict) -> None:
    """Delete the host of ``app_server``, which ``start_app_server`` returned. A host that is
    gone is fine."""
    api = _make_drukbox_api(settings)
    try:
        await api.delete_host(app_server["host_id"])
    except drukbox_sdk.SandboxNotFoundError:
        pass
    finally:
        await api.aclose()
