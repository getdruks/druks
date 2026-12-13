import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from druks.api.dependencies import SessionDep
from druks.api.exceptions import agent_error_responses
from druks.exceptions import UnknownMachineError
from druks.harnesses.exceptions import HarnessSandboxProvisioningError
from druks.secrets.exceptions import MissingSecretError

from . import exceptions
from .exceptions import IdentityDenied
from .models import IssuedSandboxSecret, SandboxIdentity
from .rigs import AgentRig

logger = logging.getLogger(__name__)

# The identity bearer is the one credential here. Dashboard cookies, personal
# access tokens, and the edge identity do not authorize a fetch.
_bearer_scheme = HTTPBearer(auto_error=False, scheme_name="sandboxIdentity")

router = APIRouter(prefix="/api/secrets", tags=["secrets"])


@router.get("/{identity_id}/{name}", include_in_schema=False)
async def secret(
    session: SessionDep,
    identity_id: str,
    name: str,
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> JSONResponse:
    """The value behind a box's placeholder. A 403 gives no reason. A 422 says that the
    source has no secret until a person acts. It names the fix. A 503 says that the source
    holds nothing valid now. The exchange then retries. Druks records each answer to a box
    that holds the secret, with the reason of a 422 or a 503."""
    credential = bearer.credentials if bearer else ""
    identity = None
    try:
        identity = await SandboxIdentity.authenticate(session, identity_id, credential, name)
        # The ref is the whole selection: the vault row and the resources.
        # Nothing in the request can pick another.
        ref = identity.get_secret_ref(name)
        # Read before the source I/O. A record older than the answer costs one more
        # refresh. A newer record hides a box that holds an old value.
        fingerprint = ref.secret.get_fingerprint()
        value, expires_at = await ref.secret.issue_token(
            tuple(ref.resources), name=ref.name, host_id=identity.host_id or ""
        )
        # The identity can die during the source I/O.
        await SandboxIdentity.authenticate(session, identity_id, credential, name)
    except IdentityDenied:
        raise HTTPException(status_code=403) from None
    except MissingSecretError as error:
        logger.warning("fetch of %s for identity %s failed: %s", name, identity_id, error)
        # The box came for the row as it is now and got no value.
        await ref.record_fingerprint(fingerprint)
        await IssuedSandboxSecret.record(session, identity_id, name, error=str(error))
        raise HTTPException(status_code=422, detail=str(error)) from None
    except Exception as error:  # noqa: BLE001 — a failed source gets a 503. The exchange retries.
        logger.warning("fetch of %s for identity %s failed: %s", name, identity_id, error)
        if identity:
            await IssuedSandboxSecret.record(session, identity_id, name, error=str(error))
        raise HTTPException(status_code=503) from None
    await ref.record_fingerprint(fingerprint)
    await IssuedSandboxSecret.record(session, identity_id, name, value=value, expires_at=expires_at)
    return JSONResponse(
        {"value": value, "expires_at": expires_at.isoformat() if expires_at else None},
        headers={"Cache-Control": "no-store"},
    )


# The rig tool of Druks' MCP server, which an agent call's key allows. The docstring is the
# tool description. The operation_id is the tool name.
agent_rig_router = APIRouter(prefix="/api/rig", tags=["rig"])


@agent_rig_router.post(
    "/provision",
    operation_id="provision_rig",
    openapi_extra={"x-destructive": False},
    responses=agent_error_responses(
        exceptions.AgentRigGoneError(),
        exceptions.RigBindError("Binding to the rig failed: the rig gave no tailcat address."),
        exceptions.RigUnavailableError(),
        exceptions.RigMachineError(
            "druks.toml declares no machine 'big'. The machines are: standard. Declare it in "
            "[sandbox.machines], or name one of them."
        ),
    ),
)
async def provision_rig(request: Request) -> dict:
    """Get the rig of this run: a second, bigger machine for the heavy commands of the
    repository, such as the test suite. The first call creates it and takes about a
    minute. A later call returns the same rig. Call it again when `ssh rig` stops working.
    The answer says how to use it."""
    if not request.state.pat:
        raise exceptions.AgentRigGoneError
    rig = await AgentRig.get_for_key(request.state.pat.token_prefix)
    try:
        await rig.provision()
    except HarnessSandboxProvisioningError as error:
        raise exceptions.RigUnavailableError from error
    except UnknownMachineError as error:
        raise exceptions.RigMachineError(str(error)) from error
    return {
        "host": "rig",
        "usage": (
            "The rig is ready. `~/rig push` copies your work to it, uncommitted and untracked "
            "files included. The copy replaces what the rig holds. Then run a command there "
            "with `ssh rig '<command>'`. The command runs in the repository. Its output comes "
            "back as the command writes it. `~/rig pull` brings back the files that a command "
            "changed there. `~/rig run '<command>'` does push, the command, and pull in one "
            "step. Ignored files, such as caches, stay on the rig."
        ),
    }
