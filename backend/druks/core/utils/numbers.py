from decimal import Decimal


def format_number(number: float) -> str:
    """``number`` with the digits that it has. Only a number of five digits or more has
    separators, so that a year reads 2026."""
    # A sum of fractions has noise after its fifteenth digit.
    exact = Decimal(f"{number:.15g}")
    separator = "," if abs(exact) >= 10_000 else ""
    return f"{exact:{separator}f}".replace("-", "−")
