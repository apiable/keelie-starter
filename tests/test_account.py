"""The account area: usage, billing, plan changes and cancels, against the demo stand-in."""

import html
import re
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from keelie_starter.app import create_app
from keelie_starter.config import Settings
from keelie_starter.db import BillingDetails, Database
from keelie_starter.demo import DemoKeelie, demo_plans
from keelie_starter.models import AutoReloadSettings, AutoReloadSuggestion
from tests.conftest import csrf_of, field_of, sign_up, subscribe

FREE, PRO, PAYG = (plan.id for plan in demo_plans())


def subscription_id_of(location: str) -> str:
    match = re.search(r"/subscriptions/([^/?]+)", location)
    assert match
    return match.group(1)


async def csrf(client: httpx.AsyncClient) -> str:
    return csrf_of((await client.get("/")).text)


async def buy_pack(client: httpx.AsyncClient, sid: str, credits: str, save: bool) -> None:
    page = await client.get(f"/subscriptions/{sid}/top-up")
    form = {"csrf": csrf_of(page.text), "credits": credits, "n": field_of(page.text, "n")}
    if save:
        form["save_card"] = "yes"
    sent = await client.post(f"/subscriptions/{sid}/top-up", data=form)
    checkout = await client.get(sent.headers["location"])
    await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={
            "csrf": csrf_of(checkout.text),
            "return_path": field_of(checkout.text, "return_path"),
        },
    )


async def test_the_home_page_leads_with_what_you_pay(client: httpx.AsyncClient) -> None:
    page = (await client.get("/")).text
    assert "From</span> $2" in page
    assert "for 10,000 credits" in page
    assert "1 API call = 1,000 credits" in page
    assert "day_length_seconds" in page
    assert "https://daylight.example.com/v1/sun?lat=60.17&amp;lon=24.94" in page


async def test_the_home_page_says_what_the_api_does(client: httpx.AsyncClient) -> None:
    page = (await client.get("/")).text
    assert "What it does" in page
    assert "Polar day and night" in page


async def test_an_empty_about_hides_the_section(keelie: DemoKeelie) -> None:
    settings = Settings(keelie_mode="demo", database_path=":memory:", about=[], _env_file=None)
    app = create_app(settings, keelie, Database(":memory:"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://site.test"
    ) as c:
        page = (await c.get("/")).text
    assert "What it does" not in page


async def test_usage_shows_the_ledger(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    keelie.use(sid, 3)
    keelie.use(sid, 4)

    page = (await client.get(f"/subscriptions/{sid}/usage")).text
    assert "Credits from your plan" in page
    assert "+1,000" in page
    # Two reports on one day are one line.
    assert page.count("<td>Used</td>") == 1
    assert "-7" in page
    assert "993" in page


async def test_a_plan_change_waits_for_next_month_and_can_be_taken_back(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    # Free grants credits each month, so a move to it waits for the 1st.
    sid = subscription_id_of(await subscribe(client, PAYG))
    page = await client.get(f"/subscriptions/{sid}/plan")
    assert "Move to Free" in page.text

    moved = await client.post(
        f"/subscriptions/{sid}/change-plan", data={"csrf": csrf_of(page.text), "plan_id": FREE}
    )
    assert moved.status_code == 303
    assert keelie.subscriptions[sid].pending_plan_id == FREE
    assert keelie.subscriptions[sid].plan_id == PAYG
    page = await client.get(f"/subscriptions/{sid}/plan")
    assert "Stay on Pay as you go" in page.text

    await client.post(
        f"/subscriptions/{sid}/change-plan", data={"csrf": csrf_of(page.text), "plan_id": PAYG}
    )
    assert keelie.subscriptions[sid].pending_plan_id is None


async def test_a_plan_change_follows_keelie(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    # The start of next month, in Keelie: the subscription is now on the new plan.
    keelie.subscriptions[sid].plan_id = PAYG

    page = await client.get(f"/subscriptions/{sid}")
    assert "Pay as you go" in page.text
    plans = await client.get("/plans")
    assert f'href="/subscriptions/{sid}">Your plan' in plans.text


async def test_cancel_ends_an_active_plan_at_the_end_of_the_month(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    answer = await client.post(f"/subscriptions/{sid}/cancel", data={"csrf": await csrf(client)})
    assert answer.status_code == 303
    assert keelie.subscriptions[sid].cancel_at_period_end
    assert keelie.subscriptions[sid].status == "active"
    page = await client.get(f"/subscriptions/{sid}/plan")
    assert "Your plan ends at the end of this month" in page.text
    assert "Move to" not in page.text


async def test_the_monthly_limit(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    token = await csrf(client)
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert 'data-value="1000"' in billing
    assert "what your plan gives you each month" in billing

    bad = await client.post(
        f"/subscriptions/{sid}/limit",
        data={"csrf": token, "spend_cap": "lots", "alert_percent": "80"},
    )
    assert bad.status_code == 422

    saved = await client.post(
        f"/subscriptions/{sid}/limit",
        data={"csrf": token, "spend_cap": "1,000", "alert_percent": "90"},
    )
    shown = (await client.get(saved.headers["location"])).text
    assert (
        "Saved. Your usage limit is 1,000 credits a month, and this site shows a warning at 90%."
        in shown
    )
    assert str(keelie.subscriptions[sid].spend_cap) == "1000"
    assert keelie.subscriptions[sid].spend_alert_percent == 90
    keelie.use(sid, 950)
    page = await client.get(f"/subscriptions/{sid}")
    assert "of your usage limit" in page.text

    await client.post(
        f"/subscriptions/{sid}/limit", data={"csrf": token, "spend_cap": "", "alert_percent": "90"}
    )
    assert keelie.subscriptions[sid].spend_cap is None


async def test_a_warning_before_the_credits_run_out(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    empty = "You have no credits"
    low = "Your credits are running low"
    page = (await client.get(f"/subscriptions/{sid}")).text
    assert empty in page
    assert f'<a href="/subscriptions/{sid}/top-up">Buy credits</a>.' in page

    await buy_pack(client, sid, "10000", save=False)
    keelie.use(sid, 7_999)
    page = (await client.get(f"/subscriptions/{sid}")).text
    assert low not in page and empty not in page

    keelie.use(sid, 1)
    for path in (f"/subscriptions/{sid}", "/"):
        assert low in (await client.get(path)).text

    keelie.use(sid, 2_001)
    for path in (f"/subscriptions/{sid}", "/"):
        page = (await client.get(path)).text
        assert empty in page and low not in page


async def test_the_credentials_page_says_why_there_is_no_token(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    path = f"/subscriptions/{sid}/credentials"
    page = html.unescape((await client.get(path)).text)
    assert "can't get a token" not in page
    # A refusal shows Keelie's answer, and not a traceback.
    assert """a=json.load(sys.stdin); print(a.get("access_token") or sys.exit(a))""" in page

    keelie.subscriptions[sid].spend_cap = Decimal(500)
    keelie.use(sid, 500)
    for reached in (path, f"/subscriptions/{sid}", "/"):
        assert "You've reached your usage limit." in (await client.get(reached)).text

    keelie.use(sid, 500)
    assert "You have no credits." in (await client.get(path)).text
    form = {"csrf": csrf_of((await client.get(path)).text), "n": "0"}
    made = (await client.post(path, data=form)).text
    assert "Try it now" in made and "You have no credits." in made


async def test_the_usage_limit_text_fits_how_much_is_used(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    await buy_pack(client, sid, "10000", save=False)
    keelie.subscriptions[sid].spend_cap = Decimal(2_000)
    pages = ("/", f"/subscriptions/{sid}")
    keelie.use(sid, 1_700)
    for path in pages:
        assert "You've used 85% of your usage limit." in (await client.get(path)).text
    # Calls can run past the limit before they stop. "Close to" and "80%" are then wrong.
    keelie.use(sid, 1_330)
    for path in (*pages, f"/subscriptions/{sid}/credentials", f"/subscriptions/{sid}/top-up"):
        page = (await client.get(path)).text
        assert "You're over your usage limit: 3,030 of 2,000 credits." in page
        assert "% of your usage limit" not in page


async def test_the_packs_page_says_when_the_usage_limit_is_what_stops_you(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    await buy_pack(client, sid, "10000", save=False)
    keelie.subscriptions[sid].spend_cap = Decimal(5_000)
    keelie.use(sid, 4_999)
    assert "More credits won't help" not in (await client.get(f"/subscriptions/{sid}/top-up")).text
    keelie.use(sid, 1)
    assert "More credits won't help" in (await client.get(f"/subscriptions/{sid}/top-up")).text


async def test_no_warning_while_the_automatic_top_up_works(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    await buy_pack(client, sid, "10000", save=True)
    sub = keelie.subscriptions[sid]
    sub.card_saved = True
    sub.auto_reload = AutoReloadSettings(threshold=5_000, pack=10_000, monthly_limit=30_000)
    keelie.use(sid, 9_000)
    assert "running low" not in (await client.get(f"/subscriptions/{sid}")).text
    sub.paused = "auto_top_up_limit"
    assert "running low" in (await client.get(f"/subscriptions/{sid}")).text


async def test_a_card_is_added_for_nothing_and_turns_the_top_up_on(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    token = await csrf(client)
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "No card is saved." in billing
    attempt = billing.split('name="attempt" value="')[1].split('"')[0]
    # The automatic top-up's notice starts the same page, not a jump to the Card box.
    notice = billing.split("Add a card to turn this on.")[1].split("</div>")[0]
    assert f'action="/subscriptions/{sid}/card"' in notice
    assert 'href="#card"' not in billing

    started = await client.post(
        f"/subscriptions/{sid}/card", data={"csrf": token, "attempt": attempt}
    )
    assert started.status_code == 303
    demo_page = await client.get(started.headers["location"])
    assert "Nothing is charged now." in demo_page.text
    # A double click gets the same page.
    again = await client.post(
        f"/subscriptions/{sid}/card", data={"csrf": token, "attempt": attempt}
    )
    assert again.headers["location"] == started.headers["location"]
    balance = keelie.subscriptions[sid].balance

    saved = await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={"csrf": token, "return_path": f"/subscriptions/{sid}/return?kind=card"},
    )
    assert saved.status_code == 303
    state = (await client.get(f"/subscriptions/{sid}/state?kind=card")).json()
    assert state["done"] is True
    assert keelie.subscriptions[sid].balance == balance
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "A card is saved." in billing
    assert "Add a card to turn this on" not in billing


async def test_save_this_card_starts_ticked_only_when_coming_to_turn_on_top_up(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert f"/subscriptions/{sid}/top-up?for=auto-top-up" in billing

    plain = (await client.get(f"/subscriptions/{sid}/top-up")).text
    from_auto = (await client.get(f"/subscriptions/{sid}/top-up?for=auto-top-up")).text

    assert 'value="yes" checked' not in plain
    assert 'value="yes" checked' in from_auto
    await buy_pack(client, sid, "10000", save=True)
    saved = (await client.get(f"/subscriptions/{sid}/top-up?for=auto-top-up")).text
    assert 'value="yes" checked' not in saved


async def test_a_card_attempt_that_is_not_ours_is_refused(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    token = await csrf(client)

    bad = await client.post(f"/subscriptions/{sid}/card", data={"csrf": token, "attempt": "x"})

    assert bad.status_code == 404
    assert keelie.checkouts == {}


async def test_automatic_top_up_needs_a_card_and_no_usage_limit(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    token = await csrf(client)
    turn_on = {
        "csrf": token,
        "turn": "on",
        "threshold": "1000",
        "pack": "10000",
        "packs_a_month": "3",
        "agree": "2026-11-23",
    }
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    # One form: the level, the pack and how many packs a month, three to start.
    form = billing.split('id="auto-top-up"')[1].split('id="limit"')[0]
    assert 'name="packs_a_month"' in form and '<option value="3" selected>3 packs a month' in form
    assert "Set a monthly limit" not in billing

    no_box = await client.post(f"/subscriptions/{sid}/auto-top-up", data=turn_on | {"agree": ""})
    assert no_box.status_code == 422

    not_ready = await client.post(f"/subscriptions/{sid}/auto-top-up", data=turn_on)
    assert not_ready.status_code == 409
    assert "Add a card to turn this on" in not_ready.text
    assert "<fieldset disabled>" in not_ready.text

    none = await client.post(
        f"/subscriptions/{sid}/auto-top-up", data=turn_on | {"packs_a_month": "0"}
    )
    assert none.status_code == 404

    # A saved card is all it needs: no usage limit.
    await buy_pack(client, sid, "10000", save=True)
    on = await client.post(f"/subscriptions/{sid}/auto-top-up", data=turn_on)
    assert on.status_code == 303
    auto = keelie.subscriptions[sid].auto_reload
    assert auto is not None and (auto.pack, auto.monthly_limit) == (10_000, 30_000)
    assert keelie.subscriptions[sid].spend_cap is None

    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "A card is saved" in billing
    assert "up to 30,000 credits a month" in billing
    assert "pi_demo_" in billing
    assert "$2.00" in billing
    assert "Paused" not in billing

    # keelie says why it buys nothing, and the page says it in plain words.
    keelie.subscriptions[sid].paused = "auto_top_up_limit"
    paused = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "Paused: we bought all the packs you allowed this month" in paused
    keelie.subscriptions[sid].paused = "spend_limit"
    paused = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "Paused: you've reached your usage limit" in paused
    keelie.subscriptions[sid].paused = None

    # A pack the automatic top-up bought reads as one, apart from the packs the user bought.
    keelie.auto_top_up(sid, 10_000)
    usage = (await client.get(f"/subscriptions/{sid}/usage")).text
    assert "Automatic top-up" in usage and "Bought a pack" in usage
    assert "(automatic top-up)" in (await client.get(f"/subscriptions/{sid}/billing")).text

    await client.post(f"/subscriptions/{sid}/auto-top-up", data={"csrf": token, "turn": "off"})
    assert keelie.subscriptions[sid].auto_reload is None


async def test_a_keelie_with_no_monthly_limit_still_reads(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    """A Keelie from before the monthly limit sends `auto_reload` without it."""
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    await buy_pack(client, sid, "10000", save=True)
    keelie.subscriptions[sid].auto_reload = AutoReloadSettings(threshold=1000, pack=10_000)

    billing = (await client.get(f"/subscriptions/{sid}/billing")).text

    assert "On: below 1,000 credits, we buy 10,000 credits." in billing
    assert '<option value="3" selected>' in billing


async def test_billing_details(client: httpx.AsyncClient, app: object) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    token = await csrf(client)
    form = {
        "csrf": token,
        "company": "Ada Ltd",
        "address": "1 Main St\nHelsinki",
        "country": "fin",
        "vat_id": "fi 1234 5678",
    }
    bad = await client.post(f"/subscriptions/{sid}/billing-details", data=form)
    assert bad.status_code == 422

    saved = await client.post(
        f"/subscriptions/{sid}/billing-details", data=form | {"country": "fi"}
    )
    assert saved.status_code == 303
    page = (await client.get(f"/subscriptions/{sid}/billing?saved=details")).text
    assert 'value="FI12345678"' in page
    assert 'value="FI"' in page
    assert "Saved." in page
    assert BillingDetails().company == ""


async def test_the_new_credential_page_fills_in_the_commands(client: httpx.AsyncClient) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    page = await client.get(f"/subscriptions/{sid}/credentials")
    made = await client.post(
        f"/subscriptions/{sid}/credentials",
        data={"csrf": csrf_of(page.text), "n": field_of(page.text, "n")},
    )
    secret = re.search(r"demo-secret-[\w-]+", made.text)
    assert secret
    assert f':{secret.group(0)}" \\' in made.text
    assert "YOUR_CLIENT_SECRET" not in made.text
    # The list page never has it.
    again = await client.get(f"/subscriptions/{sid}/credentials")
    assert secret.group(0) not in again.text
    assert "YOUR_CLIENT_SECRET" in again.text


async def test_another_users_account_pages_are_not_found(client: httpx.AsyncClient) -> None:
    await sign_up(client, "ada@example.com")
    sid = subscription_id_of(await subscribe(client, FREE))
    await client.post("/logout", data={"csrf": await csrf(client)})

    await sign_up(client, "eve@example.com")
    for path in ("usage", "billing", "plan"):
        assert (await client.get(f"/subscriptions/{sid}/{path}")).status_code == 404
    token = await csrf(client)
    for path, form in (
        ("cancel", {}),
        ("change-plan", {"plan_id": PAYG}),
        ("limit", {"spend_cap": "0"}),
        ("billing-details", {"company": "Eve"}),
    ):
        answer = await client.post(f"/subscriptions/{sid}/{path}", data={"csrf": token} | form)
        assert answer.status_code == 404


async def test_an_upgrade_on_stripes_page_moves_the_plan_once_paid(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    page = await client.get(f"/subscriptions/{sid}/plan")
    # Pro costs more each month: it is an upgrade now, with today's price on the button.
    assert "Upgrade now · $" in page.text
    assert "Switch now · nothing to pay" in page.text
    form = {"csrf": csrf_of(page.text), "plan_id": PRO}

    refused = await client.post(f"/subscriptions/{sid}/upgrade", data=form)
    assert refused.status_code == 422
    assert "Tick the box" in refused.text

    sent = await client.post(f"/subscriptions/{sid}/upgrade", data=form | {"agree": "2026-11-23"})
    assert sent.status_code == 303
    stripe_page = sent.headers["location"]
    assert stripe_page.startswith("/demo/checkout/cs_demo_")
    [made] = keelie.checkouts.values()
    assert (made.kind, made.plan_id) == ("upgrade", PRO)
    assert made.success_url.endswith(f"/subscriptions/{sid}/return?kind=upgrade&plan={PRO}")
    assert keelie.subscriptions[sid].plan_id == FREE, "not moved until Stripe says yes"

    checkout = await client.get(stripe_page)
    assert "Upgrade to Pro" in checkout.text
    await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={
            "csrf": csrf_of(checkout.text),
            "return_path": field_of(checkout.text, "return_path"),
        },
    )
    assert keelie.subscriptions[sid].plan_id == PRO
    assert keelie.subscriptions[sid].balance > 1_000
    state = await client.get(f"/subscriptions/{sid}/state?kind=upgrade&plan={PRO}")
    assert state.json()["done"] is True


@pytest.mark.parametrize("checkout", ["site"])
async def test_an_upgrade_with_the_card_form_waits_for_the_plan(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    page = await client.get(f"/subscriptions/{sid}/plan")
    sent = await client.post(
        f"/subscriptions/{sid}/upgrade",
        data={"csrf": csrf_of(page.text), "plan_id": PRO, "agree": "2026-11-23"},
    )
    assert sent.status_code == 200
    assert "Upgrade to Pro" in sent.text
    return_path = html.unescape(field_of(sent.text, "return_path"))
    assert return_path == f"/subscriptions/{sid}/return?kind=upgrade&plan={PRO}"
    state = await client.get(f"/subscriptions/{sid}/state?kind=upgrade&plan={PRO}")
    assert state.json()["done"] is False

    keelie.confirm_payment(sid)

    state = await client.get(f"/subscriptions/{sid}/state?kind=upgrade&plan={PRO}")
    assert state.json()["done"] is True


async def test_no_upgrade_is_offered_to_a_cheaper_plan(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    page = await client.get(f"/subscriptions/{sid}/plan")
    # Free costs no more than Pay as you go: it waits for next month.
    assert "Move to Free" in page.text


async def test_free_to_pay_as_you_go_switches_now_for_nothing(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    """Keelie moves a plan that costs nothing more and grants no credits at once."""
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    balance = keelie.subscriptions[sid].balance
    page = (await client.get(f"/subscriptions/{sid}/plan")).text
    assert "Switch now · nothing to pay" in page
    # Pro has a fee: still an upgrade with a price.
    assert "Upgrade now · $" in page

    moved = await client.post(
        f"/subscriptions/{sid}/upgrade",
        data={"csrf": csrf_of(page), "plan_id": PAYG, "agree": "2026-11-23"},
    )

    assert moved.status_code == 303
    sub = keelie.subscriptions[sid]
    assert (sub.plan_id, sub.balance, sub.card_saved) == (PAYG, balance, False)


async def test_billing_offers_a_pack_until_one_is_bought(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    free = subscription_id_of(await subscribe(client, FREE))
    assert (
        "/top-up"
        not in (await client.get(f"/subscriptions/{free}/billing")).text.split(
            "Payments for packs"
        )[1]
    ), "Free sells no packs"

    sid = subscription_id_of(await subscribe(client, PAYG))
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert (
        f'No packs bought yet.<br><a href="/subscriptions/{sid}/top-up">Buy credits</a>' in billing
    )

    payg = keelie.plans[PAYG]
    one_pack = payg.pricing.model_copy(update={"credit_packs": payg.pricing.credit_packs[:1]})
    keelie.plans[PAYG] = payg.model_copy(update={"pricing": one_pack})
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert ">Buy 10,000 credits for $2.00</a>" in billing

    await buy_pack(client, sid, "10000", save=False)
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "No packs bought yet." not in billing
    assert f'Newest first · <a href="/subscriptions/{sid}/top-up">Buy credits</a>' in billing


async def test_a_plan_that_ends_warns_before_a_purchase(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    await buy_pack(client, sid, "10000", save=True)
    sub = keelie.subscriptions[sid]
    sub.auto_reload = AutoReloadSettings(threshold=1000, pack=10_000, monthly_limit=10_000)
    warning = "end with it"
    assert warning not in (await client.get(f"/subscriptions/{sid}/top-up")).text

    await client.post(f"/subscriptions/{sid}/cancel", data={"csrf": await csrf(client)})
    assert warning in (await client.get(f"/subscriptions/{sid}/top-up")).text
    billing = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert "Turn this off if you don't need more until then" in billing


async def test_the_billing_page_of_a_plan_that_ends_promises_no_more_fees(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PRO))
    sub = keelie.subscriptions[sid]
    sub.status, sub.paid_period, sub.card_saved = "active", "2026-12", True
    charged = "The fee is charged to your card on the 1st"
    assert charged in (await client.get(f"/subscriptions/{sid}/billing")).text

    sub.cancel_at_period_end = True
    ending = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert charged not in ending
    assert "we charge no more fees" in ending


async def test_a_paid_plan_with_no_card_says_so_before_the_next_fee(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    """The first month's share was too small for Stripe, so nobody was asked for a card."""
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PRO))
    sub = keelie.subscriptions[sid]
    sub.status, sub.paid_period = "active", "2026-12"
    for path in ("", "/billing"):
        page = (await client.get(f"/subscriptions/{sid}{path}")).text
        assert "No card is saved for this plan." in page
        assert "$9, is due on 1 " in page

    sub.card_saved = True
    for path in ("", "/billing"):
        page = (await client.get(f"/subscriptions/{sid}{path}")).text
        assert "No card is saved for this plan." not in page


async def test_the_overview_says_when_the_next_credits_come(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    assert "The next come on 1 " in (await client.get(f"/subscriptions/{sid}")).text

    keelie.use(sid, 1000)
    empty = (await client.get(f"/subscriptions/{sid}")).text
    assert "You have no credits." in empty
    assert "Your next 1,000 come on 1 " in empty

    keelie.subscriptions[sid].cancel_at_period_end = True
    assert " come on 1 " not in (await client.get(f"/subscriptions/{sid}")).text


async def test_the_overview_shows_a_refused_automatic_top_up(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    await buy_pack(client, sid, "10000", save=True)
    sub = keelie.subscriptions[sid]
    sub.auto_reload = AutoReloadSettings(threshold=1000, pack=10_000, monthly_limit=10_000)
    assert "Your bank refused" not in (await client.get(f"/subscriptions/{sid}")).text

    sub.auto_reload_state = "failed"
    assert "Your bank refused the last automatic top-up." in (
        (await client.get(f"/subscriptions/{sid}")).text
    )
    assert "We don't try it again." in (await client.get(f"/subscriptions/{sid}/billing")).text


async def test_the_automatic_top_up_starts_from_the_plans_suggestion(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PAYG))
    assert 'name="threshold" value="1000"' in (
        (await client.get(f"/subscriptions/{sid}/billing")).text
    )

    plan = keelie.plans[PAYG]
    suggested = AutoReloadSuggestion(default_threshold=25_000, default_pack=100_000)
    pricing = plan.pricing.model_copy(update={"auto_reload": suggested})
    keelie.plans[PAYG] = plan.model_copy(update={"pricing": pricing})
    page = (await client.get(f"/subscriptions/{sid}/billing")).text
    assert 'name="threshold" value="25000"' in page
    assert '<option value="100000" selected>' in page


async def test_a_dearer_version_of_the_same_plan_is_no_upgrade(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, PRO))
    sub = keelie.subscriptions[sid]
    sub.status, sub.paid_period = "active", datetime.now(UTC).strftime("%Y-%m")
    old = keelie.plans[PRO]

    def version_two(fee: int, credits: int) -> None:
        pricing = old.pricing.model_copy(update={"fee": fee, "credits_per_period": credits})
        keelie.plans["pro-2"] = old.model_copy(
            update={"id": "pro-2", "plan_family_id": old.id, "pricing": pricing}
        )

    keelie.plans[PRO] = old.model_copy(update={"status": "archived"})
    version_two(1200, old.pricing.credits_per_period)
    assert "$12" not in (await client.get(f"/subscriptions/{sid}/plan")).text
    # One that gives more for its price is an upgrade like any other.
    version_two(1200, old.pricing.credits_per_period * 2)
    assert "$12" in (await client.get(f"/subscriptions/{sid}/plan")).text


async def test_the_account_has_an_address_of_its_own(client: httpx.AsyncClient) -> None:
    assert (await client.get("/account")).headers["location"] == "/login"
    await sign_up(client)
    assert (await client.get("/account")).headers["location"] == "/"
