"""Formatting for the pages. Display only: nothing here feeds a calculation or a call to Keelie."""

import calendar
from datetime import datetime
from decimal import Decimal, InvalidOperation

CURRENCY_SIGNS = {"usd": "$", "eur": "€", "gbp": "£"}


def money(minor: int, currency: str) -> str:
    """Integer minor units, such as 4900 usd, shown as $49.00."""
    sign = CURRENCY_SIGNS.get(currency.lower(), "")
    text = f"{minor // 100:,}.{minor % 100:02d}"
    return f"{sign}{text}" if sign else f"{text} {currency.upper()}"


def credits_text(value: str | int) -> str:
    """A credit amount from Keelie's decimal string, with thousands separators and no float."""
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if number == number.to_integral():
        return f"{int(number):,}"
    return f"{number.normalize():,f}"


def per_credit(price: int, credits: int, currency: str) -> str:
    """The price of one credit, rounded for display only."""
    each = Decimal(price) / Decimal(credits) / 100
    sign = CURRENCY_SIGNS.get(currency.lower(), "")
    shown = each.quantize(Decimal("0.01")) if each >= Decimal("0.01") else each.normalize()
    return f"{sign}{shown:f}" if sign else f"{shown:f} {currency.upper()}"


def price(minor: int, currency: str) -> str:
    """A price for a plan card: $9 rather than $9.00, and $1.50 kept as it is."""
    text = money(minor, currency)
    return text.replace(".00", "", 1) if minor % 100 == 0 else text


def month_text(period: str | None) -> str:
    """A UTC month, YYYY-MM, as December 2026."""
    if not period:
        return ""
    try:
        return datetime.strptime(period, "%Y-%m").strftime("%B %Y")
    except ValueError:
        return period


def date_text(stamp: str | None, *, with_time: bool = False) -> str:
    """An ISO time from Keelie as 21 Dec 2026, or 21 Dec 2026, 07:23 UTC."""
    if not stamp:
        return ""
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return stamp
    day = f"{moment.day} {moment.strftime('%b %Y')}"
    return f"{day}, {moment.strftime('%H:%M')} UTC" if with_time else day


def rest_of_month(amount: int, now: datetime) -> int:
    """The share of a whole month's `amount` for the days left in `now`'s UTC month, today
    included, rounded down: what Keelie charges or grants for an upgrade."""
    days = calendar.monthrange(now.year, now.month)[1]
    return amount * (days - now.day + 1) // days
