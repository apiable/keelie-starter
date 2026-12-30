"""The three ways a Consumer buys, end to end, against the demo stand-in for Keelie."""

import html
import logging
import re

import httpx
import pytest

from keelie_starter.app import create_app
from keelie_starter.config import Settings
from keelie_starter.db import Database
from keelie_starter.demo import DemoKeelie, demo_plans
from tests.conftest import PASSWORD, TERMS, csrf_of, field_of, sign_up, subscribe

FREE, PRO, PAYG = (plan.id for plan in demo_plans())


def subscription_id_of(location: str) -> str:
    match = re.search(r"/subscriptions/([^/?]+)", location)
    assert match
    return match.group(1)


async def test_the_home_page_shows_the_plans(client: httpx.AsyncClient) -> None:
    page = await client.get("/")
    assert page.status_code == 200
    assert "Daylight API" in page.text
    assert "Pay as you go" in page.text
    assert "Demo mode" in page.text
    assert "keelie-starter" in page.text


async def test_every_plan_names_the_terms_above_its_button(client: httpx.AsyncClient) -> None:
    await sign_up(client)
    page = await client.get("/plans")
    forms = re.findall(r'<form method="post" action="/subscribe".*?</form>', page.text, re.DOTALL)
    assert len(forms) == 3
    for form in forms:
        assert form.index('href="/terms"') < form.index("<button")
    # A plan with a fee has its checkbox on the payment page.
    assert ["before you pay" in form for form in forms] == ['name="agree"' not in f for f in forms]


async def test_signup_makes_one_subject(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    answer = await sign_up(client)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/plans"
    assert len(keelie.subjects) == 1


async def test_the_free_path(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    await sign_up(client)
    location = await subscribe(client, FREE)
    sid = subscription_id_of(location)
    assert keelie.subscriptions[sid].status == "active"

    page = await client.get(f"/subscriptions/{sid}/credentials")
    assert "No credentials yet" in page.text
    form = {"csrf": csrf_of(page.text), "n": field_of(page.text, "n")}

    made = await client.post(f"/subscriptions/{sid}/credentials", data=form)
    assert made.status_code == 200
    assert "Copy the secret now" in made.text
    assert made.headers["cache-control"] == "no-store"
    assert re.search(r"demo-secret-[\w-]+", made.text)

    # A double click sends the same n: the same key, the same credential, and no second secret.
    again = await client.post(f"/subscriptions/{sid}/credentials", data=form)
    assert "This credential was made already" in again.text
    assert "demo-secret-" not in again.text
    assert len(keelie.credentials) == 1

    (credential_id,) = keelie.credentials
    listed = await client.get(f"/subscriptions/{sid}/credentials")
    revoked = await client.post(
        f"/credentials/{credential_id}/revoke", data={"csrf": csrf_of(listed.text)}
    )
    assert revoked.status_code == 303
    assert keelie.credentials[credential_id].revoked_at is not None
    assert "revoked" in (await client.get(f"/subscriptions/{sid}/credentials")).text


async def test_the_paid_path(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    await sign_up(client)
    location = await subscribe(client, PRO)
    assert location.endswith("/pay")
    sid = subscription_id_of(location)

    page = await client.get(location)
    unticked = await client.post(location, data={"csrf": csrf_of(page.text)})
    assert unticked.status_code == 422

    form = {"csrf": csrf_of(page.text), "agree": field_of(page.text, "agree")}
    sent = await client.post(location, data=form)
    # To Stripe's own page: here, the demo's stand-in for it.
    assert sent.status_code == 303
    stripe_page = sent.headers["location"]
    assert stripe_page.startswith("/demo/checkout/cs_demo_")
    [made] = keelie.checkouts.values()
    assert made.kind == "pay"
    assert made.success_url == f"http://127.0.0.1:8000/subscriptions/{sid}/return?kind=pay"
    assert made.cancel_url == f"http://127.0.0.1:8000/subscriptions/{sid}/pay"
    assert keelie.subscriptions[sid].status == "past_due", "not paid until Stripe says yes"
    # A second click on "Continue" goes to the same page, not a second one.
    again = await client.post(location, data=form)
    assert again.headers["location"] == stripe_page
    assert len(keelie.checkouts) == 1

    checkout = await client.get(stripe_page)
    assert "$9.00" in checkout.text
    assert "Pay for" in checkout.text
    confirmed = await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={
            "csrf": csrf_of(checkout.text),
            "return_path": field_of(checkout.text, "return_path"),
        },
    )
    assert confirmed.headers["location"] == f"/subscriptions/{sid}/return?kind=pay"
    state = await client.get(f"/subscriptions/{sid}/state?kind=pay")
    assert state.json() == {"done": True, "status": "active", "balance": "100,000", "note": ""}
    # Bought in the middle of a month: Keelie grants the share of the days left.
    whole = keelie.subscriptions[sid].balance
    keelie.subscriptions[sid].balance = whole / 4
    state = await client.get(f"/subscriptions/{sid}/state?kind=pay")
    assert "On the 1st you get the full 100,000." in state.json()["note"]
    keelie.subscriptions[sid].balance = whole
    # Paid: the same click now goes to where the payment stands, not to a page.
    after = await client.post(location, data=form)
    assert after.headers["location"] == f"/subscriptions/{sid}/return?kind=pay"


@pytest.mark.parametrize("checkout", ["site"])
async def test_the_paid_path_with_the_card_form_on_the_site(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    location = await subscribe(client, PRO)
    assert location.endswith("/pay")
    sid = subscription_id_of(location)
    assert keelie.subscriptions[sid].status == "past_due"

    page = await client.get(location)
    unticked = await client.post(location, data={"csrf": csrf_of(page.text)})
    assert unticked.status_code == 422

    checkout = await client.post(
        location, data={"csrf": csrf_of(page.text), "agree": field_of(page.text, "agree")}
    )
    assert checkout.status_code == 200
    assert "$9.00" in checkout.text
    assert keelie.subscriptions[sid].status == "past_due", "not paid until Stripe says yes"

    # A second click on "Continue" gets the same payment, not a second one.
    again = await client.post(
        location, data={"csrf": csrf_of(page.text), "agree": field_of(page.text, "agree")}
    )
    assert again.status_code == 200
    assert len(keelie._payment_replies) == 1

    confirmed = await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={
            "csrf": csrf_of(checkout.text),
            "return_path": field_of(checkout.text, "return_path"),
        },
    )
    assert confirmed.status_code == 303
    state = await client.get(f"/subscriptions/{sid}/state?kind=pay")
    assert state.json() == {"done": True, "status": "active", "balance": "100,000", "note": ""}


async def test_the_packs_path(client: httpx.AsyncClient, keelie: DemoKeelie) -> None:
    await sign_up(client)
    location = await subscribe(client, PAYG)
    assert location.endswith("/top-up")
    sid = subscription_id_of(location)

    page = await client.get(location)
    n = field_of(page.text, "n")
    form = {"csrf": csrf_of(page.text), "credits": "10000", "n": n}
    sent = await client.post(location, data=form)
    # To Stripe's own page: here, the demo's stand-in for it.
    assert sent.status_code == 303
    stripe_page = sent.headers["location"]
    assert stripe_page.startswith("/demo/checkout/cs_demo_")
    [made] = keelie.checkouts.values()
    assert made.success_url == f"http://127.0.0.1:8000/subscriptions/{sid}/return?kind=top-up&n={n}"
    assert made.cancel_url == f"http://127.0.0.1:8000/subscriptions/{sid}/top-up"
    # A double click goes to the same page.
    again = await client.post(location, data=form)
    assert again.headers["location"] == stripe_page
    checkout = await client.get(stripe_page)
    assert "$2.00" in checkout.text

    state_url = f"/subscriptions/{sid}/state?kind=top-up&n={n}"
    assert (await client.get(state_url)).json()["done"] is False
    confirmed = await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={
            "csrf": csrf_of(checkout.text),
            # As a browser sends it: the page escapes `&`.
            "return_path": html.unescape(field_of(checkout.text, "return_path")),
        },
    )
    assert confirmed.headers["location"] == f"/subscriptions/{sid}/return?kind=top-up&n={n}"
    assert (await client.get(state_url)).json() == {
        "done": True,
        "status": "active",
        "balance": "10,000",
        "note": "",
    }
    # Paid: the same click now goes to where the payment stands, not to a page.
    after = await client.post(location, data=form)
    assert after.headers["location"] == f"/subscriptions/{sid}/return?kind=top-up&n={n}"


@pytest.mark.parametrize("checkout", ["site"])
async def test_the_packs_path_with_the_card_form_on_the_site(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    location = await subscribe(client, PAYG)
    sid = subscription_id_of(location)

    page = await client.get(location)
    n = field_of(page.text, "n")
    checkout = await client.post(
        location, data={"csrf": csrf_of(page.text), "credits": "10000", "n": n}
    )
    assert checkout.status_code == 200
    assert "$2.00" in checkout.text
    assert keelie.checkouts == {}

    await client.post(
        f"/demo/subscriptions/{sid}/confirm-payment",
        data={
            "csrf": csrf_of(checkout.text),
            "return_path": field_of(checkout.text, "return_path"),
        },
    )
    state_url = f"/subscriptions/{sid}/state?kind=top-up&n={n}"
    assert (await client.get(state_url)).json()["balance"] == "10,000"


async def test_a_pack_the_plan_does_not_sell_is_refused(client: httpx.AsyncClient) -> None:
    await sign_up(client)
    location = await subscribe(client, PAYG)
    page = await client.get(location)
    answer = await client.post(
        location, data={"csrf": csrf_of(page.text), "credits": "7", "n": "0"}
    )
    assert answer.status_code == 404


async def test_choosing_a_plan_twice_keeps_one_subscription(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    first = await subscribe(client, FREE)
    second = await subscribe(client, FREE)
    assert subscription_id_of(first) == subscription_id_of(second)
    assert len(keelie.subscriptions) == 1


async def test_another_users_subscription_is_not_found(
    app: object, client: httpx.AsyncClient
) -> None:
    await sign_up(client, "ada@example.com")
    sid = subscription_id_of(await subscribe(client, FREE))
    await client.post("/logout", data={"csrf": csrf_of((await client.get("/")).text)})

    await sign_up(client, "eve@example.com")
    for path in (f"/subscriptions/{sid}", f"/subscriptions/{sid}/credentials"):
        assert (await client.get(path)).status_code == 404


async def test_a_wrong_csrf_token_is_refused(client: httpx.AsyncClient) -> None:
    await sign_up(client)
    answer = await client.post("/subscribe", data={"csrf": "forged", "plan_id": FREE})
    assert answer.status_code == 404


@pytest.mark.parametrize(("plan_id", "status"), [(FREE, 422), (PAYG, 422), (PRO, 303)])
async def test_a_plan_without_a_fee_needs_the_terms(
    client: httpx.AsyncClient, keelie: DemoKeelie, plan_id: str, status: int
) -> None:
    await sign_up(client)
    page = await client.get("/plans")
    form = {"csrf": csrf_of(page.text), "plan_id": plan_id, "agree": "an older version"}
    answer = await client.post("/subscribe", data=form)
    assert answer.status_code == status
    assert ("Tick the box to agree" in answer.text) == (status == 422)
    [subject] = keelie.subjects
    assert len((await keelie.get_subject(subject)).subscriptions) == (status == 303)


def new_version(keelie: DemoKeelie, plan_id: str) -> str:
    """What the Provider does to change a price: the old version goes off sale."""
    old = keelie.plans[plan_id]
    new = old.model_copy(update={"id": f"{plan_id}-v2", "plan_family_id": old.family})
    keelie.plans[new.id] = new
    keelie.plans[plan_id] = old.model_copy(
        update={"status": "archived", "plan_family_id": old.family}
    )
    return new.id


async def test_a_new_version_of_a_plan_leads_to_the_one_the_person_has(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    new = new_version(keelie, FREE)

    page = await client.get("/plans")
    assert "You have an earlier version: open it" in page.text
    assert f'name="plan_id" value="{new}"' not in page.text
    form = {"csrf": csrf_of(page.text), "plan_id": new, "agree": TERMS}
    answer = await client.post("/subscribe", data=form)
    assert answer.headers["location"] == f"/subscriptions/{sid}"
    assert keelie.subscriptions[sid].plan_id == FREE

    # They can move to it themselves, from their plan's own page.
    assert new in (await client.get(f"/subscriptions/{sid}/plan")).text


async def test_a_site_that_lost_its_records_finds_the_earlier_version(keelie: DemoKeelie) -> None:
    db = Database(":memory:")
    settings = Settings(keelie_mode="demo", database_path=":memory:", _env_file=None)
    transport = httpx.ASGITransport(app=create_app(settings, keelie, db))
    async with httpx.AsyncClient(transport=transport, base_url="http://site.test") as client:
        await sign_up(client)
        sid = subscription_id_of(await subscribe(client, FREE))
        new = new_version(keelie, FREE)
        with db.connect() as rows:
            rows.execute("DELETE FROM subscriptions")
        assert await subscribe(client, new) == f"/subscriptions/{sid}"
        assert "You have an earlier version: open it" in (await client.get("/plans")).text


async def test_someone_who_canceled_can_choose_the_new_version(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    old = subscription_id_of(await subscribe(client, FREE))
    keelie.subscriptions[old].status = "canceled"
    new = new_version(keelie, FREE)
    assert subscription_id_of(await subscribe(client, new)) != old


async def test_a_private_customer_accepts_a_new_price(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    new = new_version(keelie, FREE)
    pricing = keelie.plans[new].pricing.model_copy(update={"fee": 500})
    keelie.plans[new] = keelie.plans[new].model_copy(update={"pricing": pricing})
    keelie.announce(sid, new, "2027-02", business=False)

    assert "New price from 1 February 2027" in (await client.get("/")).text
    for path in ("", "/plan"):
        shown = (await client.get(f"/subscriptions/{sid}{path}")).text
        assert "$5 a month" in shown
        assert "your plan ends on that day" in shown
        # The customer can't call off the Provider's change, so no button says so.
        assert "Stay on" not in shown

    form = {"csrf": csrf_of(shown)}
    accept = f"/subscriptions/{sid}/accept-plan-change"
    assert (await client.post(accept, data=form)).status_code == 422
    done = await client.post(accept, data=form | {"agree": TERMS})
    assert done.headers["location"] == f"/subscriptions/{sid}/plan"
    after = (await client.get(done.headers["location"])).text
    assert "You accepted the new price" in after
    assert "Accept the new price</button>" not in after

    # Called off by the Provider while the page was open.
    keelie.subscriptions[sid].plan_notice = keelie.subscriptions[sid].pending_plan_id = None
    late = await client.post(accept, data=form | {"agree": TERMS})
    assert late.status_code == 409
    assert "planned any more" in late.text


async def test_a_business_sees_a_new_price_and_has_nothing_to_do(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    keelie.announce(sid, new_version(keelie, FREE), "2027-02", business=True)
    shown = (await client.get(f"/subscriptions/{sid}")).text
    assert "You don't need to do anything" in shown.replace("&#39;", "'")
    assert "Accept the new price" not in shown


async def test_a_move_that_charges_more_needs_a_tick(
    client: httpx.AsyncClient, keelie: DemoKeelie
) -> None:
    """Such as when the plan can't be upgraded at once."""
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    page = await client.get(f"/subscriptions/{sid}/plan")
    path, form = f"/subscriptions/{sid}/change-plan", {"csrf": csrf_of(page.text), "plan_id": PRO}
    assert (await client.post(path, data=form)).status_code == 422
    assert (await client.post(path, data=form | {"agree": TERMS})).status_code == 303
    assert keelie.subscriptions[sid].pending_plan_id == PRO


async def test_the_site_keeps_the_terms_a_free_plan_agreed_to(keelie: DemoKeelie) -> None:
    db = Database(":memory:")
    settings = Settings(keelie_mode="demo", database_path=":memory:", _env_file=None)
    transport = httpx.ASGITransport(app=create_app(settings, keelie, db))
    async with httpx.AsyncClient(transport=transport, base_url="http://site.test") as client:
        await sign_up(client)
        sid = subscription_id_of(await subscribe(client, FREE))
    with db.connect() as rows:
        [row] = rows.execute("SELECT subscription_id, consent_ref FROM consents").fetchall()
    assert tuple(row) == (sid, TERMS)


async def test_pages_need_a_login(client: httpx.AsyncClient) -> None:
    answer = await client.get("/plans")
    assert answer.status_code == 303
    assert answer.headers["location"] == "/login"


@pytest.mark.parametrize(("password", "status"), [(PASSWORD, 303), ("wrong password!", 401)])
async def test_login(client: httpx.AsyncClient, password: str, status: int) -> None:
    await sign_up(client)
    await client.post("/logout", data={"csrf": csrf_of((await client.get("/")).text)})
    page = await client.get("/login")
    answer = await client.post(
        "/login",
        data={"csrf": csrf_of(page.text), "email": "ada@example.com", "password": password},
    )
    assert answer.status_code == status


async def test_no_secret_reaches_the_log(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await sign_up(client)
    sid = subscription_id_of(await subscribe(client, FREE))
    page = await client.get(f"/subscriptions/{sid}/credentials")
    made = await client.post(
        f"/subscriptions/{sid}/credentials",
        data={"csrf": csrf_of(page.text), "n": field_of(page.text, "n")},
    )
    secret = re.search(r"demo-secret-[\w-]+", made.text)
    assert secret
    assert secret.group(0) not in caplog.text
    assert PASSWORD not in caplog.text


@pytest.mark.parametrize(
    ("base_url", "called"),
    [
        ("", "https://daylight.example.com/v1/sun?"),
        ("http://127.0.0.1:8097/", "http://127.0.0.1:8097/sun?"),
    ],
)
async def test_the_example_call_goes_to_the_api_address(
    keelie: DemoKeelie, base_url: str, called: str
) -> None:
    settings = Settings(
        keelie_mode="demo", database_path=":memory:", api_base_url=base_url, _env_file=None
    )
    app = create_app(settings, keelie, Database(":memory:"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://site.test") as client:
        await sign_up(client)
        sid = subscription_id_of(await subscribe(client, FREE))
        page = await client.get(f"/subscriptions/{sid}/credentials")
    assert called in page.text
    assert "Every token is for <code>https://daylight.example.com/v1</code>" in page.text


async def test_the_pages_link_their_own_files_by_path(client: httpx.AsyncClient) -> None:
    """Behind a proxy that ends TLS, the site sees `http`. A link with a scheme would be `http` too,
    and a browser blocks it on an `https` page."""
    page = (await client.get("/signup")).text
    links = re.findall(r'<link [^>]*href="([^"]+)"', page)
    assert any(link.startswith("/static/site.css") for link in links)
    assert all(link.startswith("/") for link in links)
