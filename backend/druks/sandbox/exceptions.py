from druks.api.exceptions import AgentApiError
from druks.exceptions import DruksError


class SandboxError(DruksError):
    """Base for everything ``druks.sandbox`` raises out of its layer, except the refusals of
    the rig tool. Those are wire errors of the agent surface."""


class SandboxDownloadError(SandboxError):
    pass


class SandboxUploadError(SandboxError):
    pass


class SetupScriptError(SandboxError):
    """A declared setup path cannot resolve to package bytes."""


class TemplateNotFound(SandboxError):
    """Drukbox has no template for a requirements hash."""


class TemplateUnavailable(SandboxError):
    """A declared template cannot be leased."""


class SandboxUnreachable(SandboxError):
    """SSH cannot reach the VM again. The runner's tail loop raises it at the end of its
    reconnect window, which ends the run."""


class ExecFailed(SandboxError):
    def __init__(self, message: str, *, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class CommitNotFoundError(ExecFailed):
    """The clone of a repository holds no commit with the sha that the checkout names."""


class IdentityDenied(SandboxError):
    """A fetch names no live sandbox identity for its bearer and secret."""


class StaleSecretError(SandboxError):
    """A live sandbox still holds an older value of a secret after a refresh."""


class HostGone(SandboxError):
    """The provider says that the host no longer exists, which no retry heals.
    ``Client.attach`` raises it for a host id that Druks still holds."""


class AgentRigGoneError(AgentApiError):
    """No running call holds the key, or the box or the rig is gone."""

    status_code = 410
    code = "RIG_GONE"
    retryable = True

    def __init__(self) -> None:
        super().__init__("The rig is gone. Call provision_rig again to get a new one.")


class RigUnavailableError(AgentApiError):
    """Drukbox has no free machine for the rig, or it failed."""

    status_code = 503
    code = "RIG_UNAVAILABLE"
    retryable = True

    def __init__(self) -> None:
        super().__init__("No rig is available now. Call provision_rig again in a few minutes.")


class RigMachineError(AgentApiError):
    """The rig names a machine that druks.toml does not declare."""

    status_code = 409
    code = "RIG_NO_MACHINE"


class RigBindError(AgentApiError):
    """A step that binds a call's box to the rig failed on one of the two boxes."""

    status_code = 502
    code = "RIG_BIND_FAILED"
    retryable = True
