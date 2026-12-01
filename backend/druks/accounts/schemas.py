from datetime import datetime

from pydantic import ConfigDict, Field

from druks.accounts.enums import Role
from druks.schemas import Schema


class AccountResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    is_default: bool
    role: Role


class IdentityResponse(Schema):
    # What /api/auth/me answers: how this deployment authenticates, who the
    # request resolved to, and whether that identity still needs its first provider
    # subscription.
    auth_mode: str
    account: AccountResponse
    onboarding_required: bool
    # The account's Set up Druks, and how many of its steps are done. Both are null for
    # an account that Druks did not enroll at a first visit or sign-in.
    onboarding_conversation_id: str | None
    onboarding_steps_done: int | None


class PatResponse(Schema):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    # The token's visible handle — the secret is unrecoverable, so the prefix
    # is how a row is identified in the list and how a token string found in
    # the wild maps back to what to revoke.
    prefix: str = Field(validation_alias="token_prefix")
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    status: str
