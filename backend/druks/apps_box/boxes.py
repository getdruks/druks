"""The apps box as a host of Drukbox that runs a service."""

import drukbox_sdk

from druks.settings import Settings

from . import secrets
from .constants import SECRETS_HOST

# The port of ``druks apps serve`` in the container. Drukbox publishes it on an address of
# the machine of web.
PORT = 8100


def _get_api(settings: Settings) -> drukbox_sdk.SandboxAPI:
    return drukbox_sdk.SandboxAPI(
        base_url=settings.sandbox.service_url,
        token=settings.sandbox.service_token.get_secret_value(),
        timeout=settings.sandbox.timeout,
    )


async def start_box(settings: Settings, box_id: str, release: str) -> dict:
    """Ask Drukbox for a box that serves ``release``, and return its address and its host.
    The box holds no secret: its bearer is a placeholder, and it asks web for its values
    through the secrets proxy at its start."""
    command = ["druks", "apps", "serve", "--port", str(PORT), "--release", release]
    api = _get_api(settings)
    try:
        host = await api.create_host(
            image=settings.apps_box_image,
            # Only this provider offers a host that runs a service.
            provider="docker",
            permanent=True,
            idempotency_key=box_id,
            # A sign-in that a person makes later gets its placeholder then.
            accepts_secrets=True,
            secrets={
                "druks-apps-box": drukbox_sdk.Secret(
                    value=secrets.get_token(settings, box_id),
                    host=SECRETS_HOST,
                    auth_variable="DRUKS_APPS_BOX_TOKEN",
                )
            },
            # The image has its data directory for web, and the box keeps nothing.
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


async def stop_box(settings: Settings, box: dict) -> None:
    """Delete the host of ``box``, which ``start_box`` returned. A host that is gone is fine."""
    api = _get_api(settings)
    try:
        await api.delete_host(box["host_id"])
    except drukbox_sdk.SandboxNotFoundError:
        pass
    finally:
        await api.aclose()
