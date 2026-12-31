"""Your own pages, from SITE_DIR, on top of the starter's."""

import re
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
        # Some agents open only pages that a search index holds.
        assert "x-robots-tag" not in answer.headers
        # The home page keeps its own address.
        assert (await client.get("/")).headers["content-type"].startswith("text/html")


async def test_search_engines_get_a_list_of_the_public_pages(folder: Path) -> None:
    pages = folder / "templates" / "pages"
    (pages / "about.html").write_text("About")
    (pages / "thanks.html").write_text('<meta name="robots" content="noindex">')
    (pages / "index.md").write_text("# For agents")
    (folder / "docs" / "set-up").mkdir(parents=True)
    (folder / "docs" / "nav.toml").write_text(
        '[[tab]]\ntitle = "Docs"\n[[tab.group]]\ntitle = "Start"\n'
        'pages = ["index.md", "set-up/plans.md"]\n'
    )
    (folder / "docs" / "index.md").write_text("# Start")
    (folder / "docs" / "set-up" / "plans.md").write_text("# Plans")
    async with site(folder) as client:
        answer = await client.get("/sitemap.xml")
        assert answer.headers["content-type"].startswith("application/xml")
        listed = re.findall("<loc>(.*?)</loc>", answer.text)
        base = Settings(_env_file=None).site_url
        assert listed == [
            f"{base}{path}" for path in ("/", "/terms", "/about", "/docs", "/docs/set-up/plans")
        ]
        # A visitor who isn't signed in opens every one of them.
        for url in listed:
            assert (await client.get(url.removeprefix(base))).status_code == 200
        robots = (await client.get("/robots.txt")).text
    assert f"Sitemap: {base}/sitemap.xml" in robots
    assert "Disallow: /auth/" in robots


async def test_agents_find_your_catalog_at_both_addresses(folder: Path) -> None:
    text = '{"entries": [{"displayName": "Acme é"}]}'
    async with site(folder) as client:
        assert (await client.get("/.well-known/ard.json")).status_code == 404
        assert "Agentmap" not in (await client.get("/robots.txt")).text
    (folder / "ai-catalog.json").write_text(text, encoding="utf-8")
    async with site(folder) as client:
        for address in ("ai-catalog.json", "ard.json"):
            answer = await client.get(f"/.well-known/{address}")
            assert answer.status_code == 200
            assert answer.text == text
            assert answer.headers["content-type"].startswith("application/ai-catalog+json")
            # An agent in a browser may read it too.
            assert answer.headers["access-control-allow-origin"] == "*"
        assert "/.well-known/ard.json" in (await client.get("/robots.txt")).text


@pytest.mark.parametrize("text", ["{", "[]", "{}", '{"entries": {}}'])
def test_a_broken_catalog_stops_the_start(folder: Path, text: str) -> None:
    (folder / "ai-catalog.json").write_text(text)
    with pytest.raises(ValueError, match="is not an AI Catalog"):
        site(folder)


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


async def test_you_add_to_the_top_of_the_account_page(folder: Path) -> None:
    (folder / "templates" / "_account_top.html").write_text(
        "<h2>Connect {{ rows[0].plan.name }}{{ agents | length }}</h2>"
    )
    async with site(folder) as client:
        await sign_up(client)
        # With no plan, choosing one comes first.
        assert "<h2>Connect" not in (await client.get("/")).text
        await subscribe(client, field_of((await client.get("/plans")).text, "plan_id"))
        account = (await client.get("/")).text
    assert account.index("<h2>Connect Growth0") < account.index("Balance")


@pytest.mark.parametrize("own_terms", [False, True])
def test_a_live_site_warns_while_its_terms_are_the_placeholder(
    folder: Path, caplog: pytest.LogCaptureFixture, own_terms: bool
) -> None:
    if own_terms:
        (folder / "templates" / "terms.html").write_text("<h1>Our terms</h1>")
    settings = Settings(
        keelie_mode="live",
        keelie_api="https://api.keelie.example",
        keelie_token_url="https://api.keelie.example/token",
        keelie_client_id="site",
        keelie_client_secret="lab",
        keelie_org_id="o",
        keelie_product_id="p",
        database_path=":memory:",
        site_dir=str(folder),
        _env_file=None,
    )
    create_app(settings, db=Database(":memory:"))
    assert ("placeholder" in caplog.text) is not own_terms
