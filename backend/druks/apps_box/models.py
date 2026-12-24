from sqlalchemy import JSON
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class AppsBase(DeclarativeBase):
    """The tables that Druks keeps in the apps database. Their metadata is apart from that
    of ``druks.models.Base``, whose tables the migrations of core make."""


class Receipt(AppsBase):
    """The result of a step that ran, so that a repeated call does not run it again."""

    __tablename__ = "druks_receipts"

    run_id: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    # JSONB refuses a text with a null character, and the step would then run at each call.
    result: Mapped[object] = mapped_column(JSON)
