"""Formatting, currency conversion, and channel URL utilities."""

from __future__ import annotations

import html
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def cents_to_str(cents: int, symbol: str = "$") -> str:
    """Format integer minor units (cents) as a currency string."""
    sign = "-" if cents < 0 else ""
    abs_cents = abs(cents)
    dollars = abs_cents // 100
    rem = abs_cents % 100
    return f"{sign}{symbol}{dollars:,}.{rem:02d}"


def parse_positive_amount(text: str) -> Decimal | None:
    """Parse a positive decimal amount from user text; return None if invalid."""
    cleaned = text.strip().replace(",", "").replace("$", "")
    try:
        val = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not val.is_finite() or val <= 0:
        return None
    return val


def decimal_to_cents(amount: Decimal) -> int:
    """Convert a Decimal dollar/USDT amount to integer cents."""
    cents = (amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def etb_to_cents(etb_amount: Decimal, etb_rate: float) -> int:
    """Convert an ETB amount to base USD cents using the configured ETB/USD rate."""
    if etb_rate <= 0:
        raise ValueError("ETB rate must be positive")
    rate_dec = Decimal(str(etb_rate))
    usd = etb_amount / rate_dec
    return decimal_to_cents(usd)


def esc(value: str | None) -> str:
    """HTML-escape text safely for Telegram HTML parse mode."""
    return html.escape(value or "", quote=False)


def normalize_channel_url(raw: str | None) -> str | None:
    """Convert a Telegram @username or t.me link into a valid https://t.me/... URL."""
    val = (raw or "").strip()
    if not val:
        return None
    if val.startswith("https://") or val.startswith("http://"):
        return val
    if val.startswith("t.me/"):
        return f"https://{val}"
    if val.startswith("@"):
        return f"https://t.me/{val[1:]}"
    return None


def extract_channel_chat_id(raw: str | None) -> str | int | None:
    """Extract a chat_id (@username or numeric -100...) suitable for get_chat_member."""
    val = (raw or "").strip()
    if not val:
        return None
    if val.lstrip("-").isdigit():
        return int(val)
    if val.startswith("@"):
        return val
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if val.startswith(prefix):
            slug = val[len(prefix):].split("/", 1)[0].split("?", 1)[0]
            if slug and not slug.startswith("+"):
                return f"@{slug}"
    return None
