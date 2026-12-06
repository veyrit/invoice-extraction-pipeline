"""Exact uniform-rate USD tax arithmetic for the two declared Step 2 methods."""

import re

from tax_rounding import round_half_up

METHODS = ("SUBTOTAL_HALF_UP", "PER_LINE_HALF_UP")
# This text contract accepts up to six fractional percent digits, 0% through 100%.
_PERCENT = re.compile(r"(0|[1-9][0-9]{0,2})(?:\.([0-9]{1,6}))?")


def rate_fraction(percent: object) -> tuple[int, int] | None:
    if type(percent) is not str:
        return None
    parsed = _PERCENT.fullmatch(percent)
    if parsed is None:
        return None
    whole, fraction = parsed.groups(default="")
    scale = 10 ** len(fraction)
    numerator = int(whole) * scale + int(fraction or "0")
    denominator = 100 * scale
    return (numerator, denominator) if numerator <= denominator else None


def compute_tax(items: list[int], method: str, rate: tuple[int, int]) -> int:
    numerator, denominator = rate
    if method == "SUBTOTAL_HALF_UP":
        return round_half_up(sum(items) * numerator, denominator)
    if method == "PER_LINE_HALF_UP":
        return sum(round_half_up(item * numerator, denominator) for item in items)
    raise ValueError("an explicit supported tax method is required")
