"""Your own pages, from SITE_DIR, on top of the starter's."""

from pathlib import Path

import httpx
import pytest

from keelie_starter.app import create_app
from keelie_starter.config import Settings
from keelie_starter.db import Database


def site(folder: Path) -> httpx.AsyncClient:
    settings = Settings(
        keelie_mode="demo",
        database_path=":memory:",
        site_dir=str(folder),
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
