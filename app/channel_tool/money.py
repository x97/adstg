"""Decimal helpers for the TON/Gram user portal.

All money values are stored as decimal strings so balances never pass through
binary floating point.  Gram (formerly Toncoin) is used 1:1 with TON.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_DOWN, Decimal, InvalidOperation

_MONEY_QUANT = Decimal("0.000000001")
_ZERO = Decimal("0")


def to_money(value: object, *, default: Decimal = _ZERO) -> Decimal:
    """Parse a value into a fixed 9-decimal TON amount."""
    if isinstance(value, Decimal):
        parsed = value
    else:
        try:
            parsed = Decimal(str(value).strip())
        except (InvalidOperation, TypeError, ValueError):
            return default
    if not parsed.is_finite():
        return default
    try:
        return parsed.quantize(_MONEY_QUANT, rounding=ROUND_DOWN)
    except InvalidOperation:
        return default


def money_str(value: object, *, default: Decimal = _ZERO) -> str:
    """Canonical positive/negative decimal string without exponent."""
    parsed = to_money(value, default=default)
    text = format(parsed, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def money_float(value: object) -> float:
    """Float form for JSON/progress display only, never for arithmetic."""
    return float(to_money(value))


def is_positive(value: object) -> bool:
    return to_money(value) > 0


def advertising_refund_limit(order: Mapping[str, object]) -> Decimal:
    funded = to_money(order.get("budget_input"))
    if order.get("source") == "admin_transfer":
        funded -= to_money(order.get("platform_subsidy_ton"))
    return max(funded, _ZERO)
