"""Your own pages, from SITE_DIR, on top of the starter's."""

from pathlib import Path

import httpx
import pytest

from keelie_starter.app import create_app
from keelie_starter.config import Settings
from keelie_starter.db import Database
from tests.conftest import csrf_of, field_of, sign_up, subscribe


def site(folder: Path, *, credentials_page: bool = True) -> httpx.AsyncClient:
    settings = Settings(
        keelie_mode="demo",
        database_path=":memory:",
        site_dir=str(folder),
        credentials_page=credentials_page,
        demo_currency="eur",
        demo_plans=[{"name": "Growth", "pricing": {"fee": 49900, "credits_per_period": 2500}}],
        _env_file=None,
    )
    app = create_app(settings, db=Database(":memory:"))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://site.test")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "templates" / "pages").mkdir(parents=True)
    (tmp_path / "static").mkdir()
    return tmp_path


async def test_your_page_replaces_the_starters(folder: Path) -> None:
    (folder / "templates" / "home.html").write_text("<h1>Mine</h1>{{ plans[0].name }}")
    async with site(folder) as client:
        assert (await client.get("/")).text == "<h1>Mine</h1>Growth"
        # Every other page is still the starter's.
        assert "Sign up" in (await client.get("/signup")).text


async def test_a_new_page_has_an_address(folder: Path) -> None:
    pages = folder / "templates" / "pages"
    (pages / "how-it-works.html").write_text(
        '{% extends "base.html" %}{% block content %}Like this{% endblock %}'
    )
    # A name the site uses itself keeps the site's page.
    (pages / "terms.html").write_text("not this one")
    (folder / "static" / "logo.svg").write_text("<svg/>")
    async with site(folder) as client:
        answer = await client.get("/how-it-works")
        assert answer.status_code == 200
        assert "Like this" in answer.text
        assert "not this one" not in (await client.get("/terms")).text
        assert (await client.get("/site/logo.svg")).text == "<svg/>"
        assert (await client.get("/pages/how-it-works")).status_code == 404


async def test_a_markdown_page_is_sent_as_it_is(folder: Path) -> None:
    text = "# Acme, for agents\n\n{{ not a template }} & <b>é</b>\n"
    (folder / "templates" / "pages" / "index.md").write_text(text, encoding="utf-8")
    async with site(folder) as client:
        answer = await client.get("/index.md")
        assert answer.status_code == 200
        assert answer.text == text
        assert answer.headers["content-type"] == "text/markdown; charset=utf-8"
        assert answer.headers["x-robots-tag"] == "noindex"
        # The home page keeps its own address.
        assert (await client.get("/")).headers["content-type"].startswith("text/html")


async def test_demo_plans_are_yours(folder: Path) -> None:
    async with site(folder) as client:
        home = (await client.get("/")).text
    assert "Growth" in home
    assert "€499" in home
    assert "Pro</h3>" not in home


def test_a_missing_folder_stops_the_start(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="SITE_DIR"):
        site(tmp_path / "nowhere")


async def test_you_say_what_a_customer_does_first(folder: Path) -> None:
    templates = folder / "templates"
    (templates / "_no_plan.html").write_text("Choose one, then connect your agent.")
    (templates / "_overview_top.html").write_text("<h2>Connect {{ subscription.status }}</h2>")
    (templates / "_get_started.html").write_text("<h2>Your part</h2>")
    async with site(folder) as client:
        await sign_up(client)
        assert "then connect your agent" in (await client.get("/")).text
        plan_id = field_of((await client.get("/plans")).text, "plan_id")
        pay = await subscribe(client, plan_id)
        overview = (await client.get(pay.removesuffix("/pay"))).text
    assert overview.index("Connect past_due") < overview.index("Balance")
    assert "Your part" in overview
    assert "Make a credential" not in overview


@pytest.mark.parametrize("shown", [True, False])
async def test_the_credentials_pages_can_be_off(folder: Path, shown: bool) -> None:
    async with site(folder, credentials_page=shown) as client:
        await sign_up(client)
        plan_id = field_of((await client.get("/plans")).text, "plan_id")
        plan = (await subscribe(client, plan_id)).removesuffix("/pay")
        usage = await client.get(f"{plan}/usage")
        assert (">Credentials</a>" in usage.text) is shown
        page = await client.get(f"{plan}/credentials")
        assert page.status_code == (200 if shown else 404)
        # Hidden is also off: a sent form makes nothing. An unpaid plan sends it back otherwise.
        sent = {"csrf": csrf_of(usage.text), "n": "0"}
        made = await client.post(f"{plan}/credentials", data=sent)
        assert made.status_code == (303 if shown else 404)


async def test_your_first_steps_stay_until_the_customer_is_done(folder: Path) -> None:
    (folder / "templates" / "_account_top.html").write_text(
        "<h2>Connect {{ rows[0].plan.name }}</h2>"
        '<form method="post" action="/first-steps/done">'
        '<input type="hidden" name="csrf" value="{{ csrf }}"></form>'
    )
    async with site(folder) as client:
        await sign_up(client)
        # With no plan, choosing one comes first.
        assert "<h2>Connect" not in (await client.get("/")).text
        await subscribe(client, field_of((await client.get("/plans")).text, "plan_id"))
        account = (await client.get("/")).text
        assert account.index("<h2>Connect Growth") < account.index("Balance")
        assert (await client.post("/first-steps/done", data={"csrf": "no"})).status_code == 404
        assert "<h2>Connect" in (await client.get("/")).text
        for _ in range(2):  # A second click changes nothing.
            done = await client.post("/first-steps/done", data={"csrf": csrf_of(account)})
            assert (done.status_code, done.headers["location"]) == (303, "/")
        assert "<h2>Connect" not in (await client.get("/")).text
