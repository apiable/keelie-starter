import re
from pathlib import Path

import pytest
from pydantic import ValidationError

import keelie_starter
from keelie_starter.config import Settings
from keelie_starter.display import credits_text, money, per_credit


@pytest.mark.parametrize(
    ("minor", "currency", "shown"),
    [(900, "usd", "$9.00"), (123456, "eur", "€1,234.56"), (5, "sek", "0.05 SEK")],
)
def test_money(minor: int, currency: str, shown: str) -> None:
    assert money(minor, currency) == shown


@pytest.mark.parametrize(("value", "shown"), [("100000", "100,000"), ("10.50", "10.5"), ("x", "x")])
def test_credits_text(value: str, shown: str) -> None:
    assert credits_text(value) == shown


def test_per_credit_keeps_small_prices() -> None:
    assert per_credit(200, 10_000, "usd") == "$0.0002"
    assert per_credit(500, 100, "usd") == "$0.05"


def test_live_mode_says_what_is_missing() -> None:
    with pytest.raises(ValidationError) as raised:
        Settings(keelie_mode="live", _env_file=None)
    assert "KEELIE_API" in str(raised.value)
    assert "KEELIE_CLIENT_SECRET" in str(raised.value)


LIVE = {
    "keelie_mode": "live",
    "keelie_api": "https://keelie.test",
    "keelie_token_url": "https://keelie.test/realms/keelie/protocol/openid-connect/token",
    "keelie_client_id": "site",
    "keelie_org_id": "org",
    "keelie_product_id": "prod",
}


def test_live_mode_takes_one_way_to_sign_in(tmp_path: Path) -> None:
    file = tmp_path / "keelie-site.pem"
    file.write_text("line 1\nline 2\n")

    from_file = Settings.model_validate(LIVE | {"keelie_private_key_file": str(file)})
    assert from_file.keelie_key == "line 1\nline 2\n"
    # A host that keeps the variable on one line.
    from_variable = Settings.model_validate(LIVE | {"keelie_private_key": "line 1\\nline 2\\n"})
    assert from_variable.keelie_key == "line 1\nline 2\n"
    assert "line 1" not in repr(from_variable)
    assert Settings.model_validate(LIVE | {"keelie_client_secret": "s"}).keelie_key is None

    with pytest.raises(ValidationError, match="only one"):
        Settings.model_validate(LIVE | {"keelie_client_secret": "s", "keelie_private_key": "k"})


def test_demo_mode_needs_nothing() -> None:
    assert Settings(_env_file=None).demo


def test_no_page_has_a_script_of_its_own() -> None:
    """A site that sends a content security policy blocks inline scripts and `onsubmit`, silently: a
    cancel button that asked "are you sure?" then cancels at once. Two are known: the docs' one
    line, which a policy names by hash, and the card form of CHECKOUT=site, which needs Stripe's."""
    templates = Path(keelie_starter.__file__).parent / "templates"
    found = {
        path.name
        for path in templates.rglob("*.html")
        if re.search(r"<script>|\son[a-z]+=", path.read_text())
    }
    assert found == {"docs.html", "checkout.html"}
