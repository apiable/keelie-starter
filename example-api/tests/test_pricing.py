import pytest

from daylight.pricing import credits_per_call


def test_a_call_costs_a_thousand_credits_unless_set() -> None:
    assert credits_per_call({}) == 1000
    assert credits_per_call({"CREDITS_PER_CALL": ""}) == 1000
    assert credits_per_call({"CREDITS_PER_CALL": "1"}) == 1
    assert credits_per_call({"CREDITS_PER_CALL": "1000"}) == 1000


@pytest.mark.parametrize("raw", ["0", "-5", "1.5", "lots"])
def test_a_price_that_is_not_a_whole_number_above_zero_is_refused(raw: str) -> None:
    with pytest.raises(ValueError, match="CREDITS_PER_CALL"):
        credits_per_call({"CREDITS_PER_CALL": raw})
