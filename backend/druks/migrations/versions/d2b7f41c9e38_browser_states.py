"""Keep one browser state for each owner, the workflows that a person lets use a
browser profile, and the access level of each sandbox secret. A browser profile keeps no
state of its own.

Revision ID: d2b7f41c9e38
Revises: c41e7a9d2b60
Create Date: 2026-12-26 18:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy_encrypted_field import utils

from druks.core.models import uuid7_str

# revision identifiers, used by Alembic.
revision: str = "d2b7f41c9e38"
down_revision: str | Sequence[str] | None = "c41e7a9d2b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "browser_profiles",
        sa.Column("workflows", postgresql.JSONB(), server_default="[]", nullable=False),
    )
    op.add_column(
        "sandbox_secret_refs", sa.Column("access", sa.String(), nullable=False, server_default="")
    )
    op.alter_column("sandbox_secret_refs", "access", server_default=None)
    op.create_table(
        "browser_states",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.id", ondelete="RESTRICT")),
        sa.Column("storage_state", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint(
            "account_id", name="browser_states_account_key", postgresql_nulls_not_distinct=True
        ),
    )
    bind = op.get_bind()
    # A profile kept the storage state of its sign-in window. The states of the
    # profiles of one owner become the state of that owner. Where two of them hold a
    # domain, the one of the later sign-in wins. A profile directory stays in its
    # profile: a browser reads its state at the first use of the profile.
    logins = bind.execute(
        sa.text(
            "SELECT account_id, payload FROM browser_profiles "
            "WHERE payload_format = 'storage_state' AND deleted_at IS NULL "
            "AND length(payload) > 0 ORDER BY last_refreshed_at NULLS FIRST"
        )
    ).all()
    states: dict[str | None, dict[str, dict]] = {}
    for account_id, envelope in logins:
        cookies: dict[str, list[dict]] = {}
        origins: dict[str, dict] = {}
        try:
            login = json.loads(utils.decrypt(bytes(envelope), "browser_profiles.payload"))
            for cookie in login.get("cookies", []):
                cookies.setdefault(cookie["domain"], []).append(cookie)
            for origin in login.get("origins", []):
                origins[origin["origin"]] = origin
        except (ValueError, KeyError, TypeError, AttributeError):
            # An upload was not checked, so a payload can be a file that is no storage
            # state. Its profile opens with nobody signed in.
            continue
        state = states.setdefault(account_id, {"cookies": {}, "origins": {}})
        state["cookies"].update(cookies)
        state["origins"].update(origins)
    for account_id, state in states.items():
        storage_state = {
            "cookies": [cookie for cookies in state["cookies"].values() for cookie in cookies],
            "origins": list(state["origins"].values()),
        }
        bind.execute(
            sa.text(
                "INSERT INTO browser_states (id, account_id, storage_state) "
                "VALUES (:id, :account_id, :storage_state)"
            ).bindparams(
                id=uuid7_str(),
                account_id=account_id,
                storage_state=utils.encrypt(
                    json.dumps(storage_state).encode(), "browser_states.storage_state"
                ),
            )
        )
    bind.execute(
        sa.text("UPDATE browser_profiles SET payload = '' WHERE payload_format = 'storage_state'")
    )
    op.drop_constraint("browser_profiles_payload_format_check", "browser_profiles", type_="check")
    op.drop_column("browser_profiles", "payload_format")


def downgrade() -> None:
    # The states do not go back into the profiles: each person signs in again.
    op.add_column(
        "browser_profiles",
        sa.Column("payload_format", sa.String(16), nullable=False, server_default="profile_dir"),
    )
    op.alter_column("browser_profiles", "payload_format", server_default=None)
    op.create_check_constraint(
        "browser_profiles_payload_format_check",
        "browser_profiles",
        "payload_format IN ('storage_state', 'profile_dir')",
    )
    op.execute(
        "UPDATE browser_profiles SET status = 'needs_login' "
        "WHERE length(payload) = 0 AND status <> 'needs_login'"
    )
    op.drop_table("browser_states")
    op.drop_column("sandbox_secret_refs", "access")
    op.drop_column("browser_profiles", "workflows")
