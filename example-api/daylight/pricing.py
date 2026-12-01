"""What one good call to Daylight costs, in credits. The Provider decides it, not Keelie.

Keelie's plans hold the fee, the included credits and the packs. The price of a call is the
number this API hands the SDK after each good answer, and Keelie takes that off the balance.
"""

from collections.abc import Mapping


def credits_per_call(env: Mapping[str, str]) -> int:
    """`CREDITS_PER_CALL`, 1 unless set. Raise it on a test copy to reach a limit in a few calls."""
    raw = env.get("CREDITS_PER_CALL", "").strip() or "1"
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"CREDITS_PER_CALL must be a whole number, not {raw!r}") from None
    if value < 1:
        raise ValueError("CREDITS_PER_CALL must be 1 or more")
    return value
