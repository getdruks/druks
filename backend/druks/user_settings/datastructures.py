from typing import Literal, NamedTuple, get_args

# Lowest first.
Effort = Literal["low", "medium", "high", "xhigh", "max"]
ALLOWED_EFFORTS: tuple[str, ...] = get_args(Effort)


def list_efforts_down_from(effort: str | None) -> list[str]:
    """The level and each lower one, highest first: the levels a model may run at."""
    if not effort:
        return []
    return list(ALLOWED_EFFORTS[ALLOWED_EFFORTS.index(effort) :: -1])


class ResolvedChoice(NamedTuple):
    value: str
    source: Literal["override", "default"]


class ResolvedTimeout(NamedTuple):
    value: int
    # declared: the instruction's own timeout field.
    source: Literal["override", "declared", "default"]
