from enum import StrEnum
from typing import ClassVar

from druks.exceptions import DruksError


class Retry(StrEnum):
    # Spaced attempts now, once the quota window resets, once a person adds credit, or
    # not at all.
    TRANSIENT = "transient"
    QUOTA = "quota"
    CREDIT = "credit"
    NEVER = "never"


class HarnessError(DruksError):
    # Recorded beside the message on the failed call and its run; "" means
    # unclassified, which is never retried.
    code: ClassVar[str] = ""
    retry: ClassVar[Retry] = Retry.NEVER
    retry_delays: ClassVar[tuple[int, ...]] = ()


class StreamJsonError(ValueError):
    """Claude's ``--output-format stream-json`` produced no usable events."""


class HarnessTimeoutError(HarnessError):
    """The full per-operation budget elapsed. Never auto-retried: the spend
    was real and a rerun may just spend it again — that's the operator's
    call."""

    code = "timeout"


class HarnessOverloadedError(HarnessError):
    code = "overloaded"
    retry = Retry.TRANSIENT
    retry_delays = (300, 900)


class HarnessRateLimitError(HarnessError):
    code = "rate_limited"
    retry = Retry.QUOTA


class HarnessUsageLimitError(HarnessError):
    code = "usage_limit"
    retry = Retry.QUOTA


class HarnessKnownLimitError(HarnessUsageLimitError):
    """The provider refused the last call of the model for a usage limit that has not
    reset. Druks did not start this call, so no provider refused it."""


class HarnessSpendLimitError(HarnessError):
    code = "spend_limit"


class HarnessCreditError(HarnessError):
    """The credit of the API key that the call bills is used up. No time ends this: a
    person adds credit at the provider. The call gives its ``model`` and the fingerprint of
    its key, which a new key changes. A call on a subscription has no key."""

    code = "credit_exhausted"
    retry = Retry.CREDIT
    key_fingerprint: str | None = None
    model: str = ""


class HarnessKnownCreditError(HarnessCreditError):
    """The provider refused another call of the model on the API key, and Druks still holds
    the calls back. Druks did not start this call, so no provider refused it."""

    wait_seconds: float = 0


class HarnessAuthError(HarnessError):
    code = "auth"


class HarnessInvalidOutputError(HarnessError):
    code = "invalid_output"
    retry = Retry.TRANSIENT
    # Immediate: nothing throttled us, so waiting buys nothing.
    retry_delays = (0,)


class HarnessSandboxError(HarnessError):
    """Transient because every attempt provisions or re-attaches its host,
    which covers both the unreachable and the gone-for-good VM."""

    code = "sandbox"
    retry = Retry.TRANSIENT
    retry_delays = (60, 300)


class HarnessSandboxProvisioningError(HarnessSandboxError):
    """Provisioning or transport failure during host creation, attach, or SSH setup.

    Inherits the transient retry schedule from HarnessSandboxError; uses
    ``sandbox_provisioning`` so exhausted retries record a named failure code."""

    code = "sandbox_provisioning"


class OAuthTokenError(DruksError):
    """No usable subscription is available.

    ``tag`` is a short, stable code surfaced on the usage snapshot's
    ``error`` column: ``no_token`` (subscription present, no access token),
    ``token_expired`` (past expiry; the refresh cron hasn't caught up).
    """

    def __init__(self, tag: str, message: str | None = None) -> None:
        super().__init__(message or tag)
        self.tag = tag


class GrantError(DruksError):
    """A token-refresh grant produced no usable grant. ``tag`` is the short,
    stable code recorded on the rotation report: ``network`` (request never
    completed), ``invalid_grant`` (provider revoked/rejected the refresh
    token — reconnect to fix), ``bad_response`` (200 with an unusable body),
    or ``http_<status>``."""

    def __init__(self, tag: str) -> None:
        super().__init__(tag)
        self.tag = tag


class ConnectError(DruksError):
    """A connect flow could not complete — expired/single-use pending state, a
    paste with no code, a state mismatch, or a provider-rejected exchange. The
    message is user-facing (surfaced inline in the Settings card)."""


class KeyCheckError(DruksError):
    """An API key did not pass its check: the provider refused it, or did not answer.
    The message is user-facing."""


class ProviderEntryError(DruksError):
    """druks.toml configures a provider that only an admin can connect. The start stops."""


class HarnessNotConnectedError(HarnessError):
    """The run's provider holds no subscription for the account, so nothing that needs
    auth can run. Settings → Providers is the only credential path."""

    code = "not_connected"


class HarnessHookError(HarnessError):
    """The agent finished and a hook of the call never ran. Never auto-retried:
    a rerun on the same box fails the same way and spends again."""

    code = "hook_not_run"


class HarnessFirstByteTimeoutError(HarnessError):
    """A harness subprocess produced zero stdout bytes within the
    first-byte deadline and was killed.

    Distinct from :class:`HarnessTimeoutError` (which represents the
    full per-operation budget elapsing) so callers can decide whether
    to retry vs. escalate. A first-byte miss almost always indicates
    a pre-LLM wedge in the CLI (event-loop hang, MCP load failure,
    upstream HTTP stall the CLI didn't surface) rather than slow
    legitimate inference, so retries are usually safe.
    """

    code = "first_byte"
    retry = Retry.TRANSIENT
    # Two immediate retries: the failed attempt cost 90 seconds, not minutes,
    # and the wedge is CLI-local — waiting buys nothing.
    retry_delays = (0, 0)


class CatalogError(DruksError):
    """A provider's model list could not be read. ``tag`` names why:
    ``network``, ``timeout``, ``unparseable``, ``unexpected_payload``,
    ``empty_list``, or ``http_<status>``."""

    def __init__(self, tag: str) -> None:
        super().__init__(tag)
        self.tag = tag


class AgentConfigError(HarnessError):
    """A (harness, model, billing) triple no installed harness runs; a 422."""
