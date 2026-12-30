"""Your documentation: Markdown in `SITE_DIR/docs`, served at /docs."""

from pathlib import Path

import httpx
import pytest

from keelie_starter.app import SAMPLE_DOCS, create_app
from keelie_starter.config import Settings
from keelie_starter.db import Database
from keelie_starter.docs import load, slug
from tests.test_site_dir import site

NAV = """
[[tab]]
title = "Docs"

[[tab.group]]
title = "Start"
pages = [{ file = "index.md", title = "Overview" }, "guides/first-call.md"]

[[tab]]
title = "Reference"

[[tab.group]]
title = "API"
pages = ["api/index.md"]
"""

INDEX = """# Acme docs

What Acme does.

<!-- cards -->
- [First call](guides/first-call.md): Call it once.

[Errors](api/index.md#not-found), [Terms](/terms) and [elsewhere](https://example.com).
"""

FIRST_CALL = """# Your first call

Get a token, then call.

## Call it

```python tab="Python" title="main.py"
print("orders")
```

```go tab="Go"
fmt.Println("orders")
```

> **Warning:** never commit it.

> A quote with no word of its own.

<script>alert(1)</script>

## Call it
"""

API = "# API\n\nEvery operation.\n\n## Not found\n\n| Code | Why |\n|---|---|\n| `404` | Gone |\n"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    for file, text in {
        "nav.toml": NAV,
        "index.md": INDEX,
        "guides/first-call.md": FIRST_CALL,
        "api/index.md": API,
    }.items():
        (docs / file).parent.mkdir(parents=True, exist_ok=True)
        (docs / file).write_text(text)
    return tmp_path


async def test_a_site_with_no_docs_has_no_link(tmp_path: Path) -> None:
    async with site(tmp_path) as client:
        assert (await client.get("/docs")).status_code == 404
        assert ">Docs</a>" not in (await client.get("/")).text


async def test_the_demo_shows_sample_docs(client: httpx.AsyncClient) -> None:
    assert load(SAMPLE_DOCS).problems == []
    assert '<a href="/docs">Docs</a>' in (await client.get("/")).text
    assert "Daylight docs" in (await client.get("/docs")).text
    assert "Payment required" in (await client.get("/docs/errors")).text


async def test_a_live_site_never_shows_the_sample() -> None:
    settings = Settings(
        keelie_mode="live",
        keelie_api="https://api.keelie.test",
        keelie_token_url="https://api.keelie.test/token",
        keelie_client_id="site",
        keelie_client_secret="s",
        keelie_org_id="org",
        keelie_product_id="product",
        database_path=":memory:",
        _env_file=None,
    )
    app = create_app(settings, db=Database(":memory:"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://site.test") as client:
        assert (await client.get("/docs")).status_code == 404


async def test_the_docs_have_a_frame_and_a_link(folder: Path) -> None:
    async with site(folder) as client:
        assert '<a href="/docs">Docs</a>' in (await client.get("/")).text
        page = (await client.get("/docs")).text
        assert "<title>Acme docs" in page
        assert '<meta name="description" content="What Acme does.">' in page
        assert page.count("<h1") == 1
        assert '<a href="/docs/guides/first-call">First call</a>' in page  # a card
        assert '<ul class="cards">' in page
        assert 'href="/docs/api#not-found"' in page  # api/index.md is /docs/api
        assert 'href="/terms"' in page
        assert 'href="https://example.com"' in page
        # The next page of the tab, and none before the first.
        assert '<a class="next" href="/docs/guides/first-call">' in page
        assert "<span>Previous</span>" not in page
        assert (await client.get("/docs/api")).status_code == 200
        assert (await client.get("/docs/nope")).status_code == 404
        assert (await client.get("/docs/nav.toml")).status_code == 404


async def test_code_callouts_and_html(folder: Path) -> None:
    async with site(folder) as client:
        page = (await client.get("/docs/guides/first-call")).text
    assert page.count('role="tab"') == 2
    assert "main.py" in page
    assert 'class="callout warning"' in page
    assert 'class="callout note"' in page
    # HTML in a page is text, never markup.
    assert "<script>alert(1)" not in page
    assert "&lt;script&gt;alert(1)" in page
    # Two headings with one name have two anchors.
    assert 'id="call-it"' in page
    assert 'id="call-it-1"' in page


async def test_agents_read_markdown_and_the_list(folder: Path) -> None:
    async with site(folder) as client:
        moved = await client.get("/docs/api.md")
        assert (moved.status_code, moved.headers["location"]) == (301, "/docs/api/index.md")
        raw = await client.get("/docs/guides/first-call.md")
        assert raw.headers["link"].endswith('/docs/guides/first-call>; rel="canonical"')
        assert raw.text == FIRST_CALL
        assert raw.headers["content-type"].startswith("text/markdown")
        listing = (await client.get("/docs/llms.txt")).text
        assert "/docs/guides/first-call.md): Get a token, then call." in listing
        rows = (await client.get("/docs/search.json")).json()
    found = [row["url"] for row in rows if "404" in row["text"]]
    assert found == ["/docs/api#not-found"]


def test_the_check_finds_what_leads_nowhere(folder: Path) -> None:
    docs = folder / "docs"
    assert load(docs).problems == []
    (docs / "index.md").write_text("# A\n\n[x](gone.md) [y](api/index.md#nope) [z](#none)\n")
    (docs / "lost.md").write_text("# Lost\n")
    assert load(docs).problems == [
        "lost.md is not in nav.toml, so nobody finds it",
        "index.md links to gone.md, and there is no such page",
        "index.md links to api/index.md#nope, and there is no such heading",
        "index.md links to index.md#none, and there is no such heading",
    ]


def test_a_page_that_is_not_there_stops_the_start(folder: Path) -> None:
    (folder / "docs" / "api" / "index.md").unlink()
    with pytest.raises(ValueError, match=r"api/index\.md, and there is no such file"):
        load(folder / "docs")


def test_an_anchor_is_the_one_github_gives() -> None:
    assert slug("Sign in with a key pair, not a secret") == "sign-in-with-a-key-pair-not-a-secret"
    assert slug("`GET /orders/{id}`") == "get-ordersid"
