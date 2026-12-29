"""Your API's documentation: Markdown files in `SITE_DIR/docs`, served at /docs.

`nav.toml` in that folder names the tabs, the groups and the pages, in the order a reader sees them.
Every page is also served as Markdown, at the same address with `.md`, for agents. The pages are
read once, when the site starts.

    python -m keelie_starter.docs path/to/docs

checks the folder: every link and every anchor inside it, and that each file is in `nav.toml`.
"""

import json
import re
import shlex
import sys
import tomllib
from collections.abc import Iterator, MutableMapping, Sequence
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from posixpath import dirname, normpath
from typing import Any
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

# What the head of a code block says, when the block has no title of its own.
LANGUAGES = {
    "bash": "Terminal",
    "sh": "Terminal",
    "python": "Python",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "go": "Go",
    "ruby": "Ruby",
    "csharp": "C#",
    "php": "PHP",
    "json": "JSON",
    "toml": "TOML",
    "yaml": "YAML",
    "ini": "Settings",
    "http": "HTTP",
}

CARDS = "<!-- cards -->"
_WARNING = re.compile(r"^\*\*(Warning|Caution)\b")
# The text of one section in the search index. Enough to find it, and the index stays small.
_SEARCH_CHARS = 1200


@dataclass(frozen=True)
class Heading:
    level: int
    id: str
    text: str


@dataclass(frozen=True)
class Section:
    """A heading and the text under it: one result of a search."""

    id: str
    title: str
    text: str


@dataclass(frozen=True)
class Page:
    file: str  # "sdks/python.md"
    title: str
    nav_title: str
    description: str
    markdown: str
    html: str
    headings: tuple[Heading, ...]
    sections: tuple[Section, ...]
    links: tuple[tuple[str, str], ...]  # (file, anchor) of each link to another page
    anchors: frozenset[str]

    @property
    def url(self) -> str:
        return url_of(self.file)


@dataclass(frozen=True)
class Group:
    title: str
    pages: tuple[Page, ...]


@dataclass(frozen=True)
class Tab:
    title: str
    groups: tuple[Group, ...]

    @property
    def pages(self) -> list[Page]:
        return [page for group in self.groups for page in group.pages]

    @property
    def url(self) -> str:
        return self.pages[0].url


@dataclass(frozen=True)
class Place:
    """Where a page is: what the frame around it shows."""

    page: Page
    tab: Tab
    group: Group
    previous: Page | None
    next: Page | None


@dataclass
class Docs:
    tabs: tuple[Tab, ...]
    places: dict[str, Place] = field(default_factory=dict)  # by address
    problems: list[str] = field(default_factory=list)

    @property
    def pages(self) -> list[Page]:
        return [page for tab in self.tabs for page in tab.pages]

    def search_index(self) -> str:
        """What the browser searches: one row for each section."""
        rows = [
            {
                "url": page.url + (f"#{section.id}" if section.id else ""),
                "page": page.title,
                "title": section.title,
                "in": f"{tab.title} / {group.title}",
                "text": section.text,
            }
            for tab in self.tabs
            for group in tab.groups
            for page in group.pages
            for section in page.sections
        ]
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))

    def llms_txt(self, site_name: str, site_url: str) -> str:
        """The list of the pages, as Markdown, for an agent (llmstxt.org)."""
        lines = [f"# {site_name} docs", "", "Each link is a page as Markdown."]
        for tab in self.tabs:
            for group in tab.groups:
                lines += ["", f"## {tab.title}: {group.title}", ""]
                lines += [
                    f"- [{page.title}]({site_url}/docs/{page.file}): {page.description}"
                    for page in group.pages
                ]
        return "\n".join(lines) + "\n"


def url_of(file: str) -> str:
    path = file.removesuffix(".md")
    if path == "index":
        return "/docs"
    return "/docs/" + path.removesuffix("/index")


def slug(text: str) -> str:
    """The anchor GitHub gives a heading, so one link works there and here."""
    kept = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return kept.replace(" ", "-")


def plain(token: Token) -> str:
    """The text of an inline token, with no markup."""
    parts = []
    for child in token.children or []:
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return "".join(parts)


# Code


def fence_options(info: str) -> tuple[str, dict[str, str]]:
    """`python tab="Python" title="main.py"`: the language, and what follows it."""
    try:
        words = shlex.split(info)
    except ValueError:
        words = info.split()
    if not words:
        return "", {}
    options = dict(word.split("=", 1) for word in words[1:] if "=" in word)
    return words[0], options


def code_html(code: str, language: str) -> str:
    try:
        # `startinline`: a PHP example without `<?php` is PHP too.
        lexer = get_lexer_by_name(
            language or "text", **({"startinline": True} if language == "php" else {})
        )
    except ClassNotFound:
        return escape(code)
    return str(highlight(code, lexer, HtmlFormatter(nowrap=True)))


COPY = '<button class="copy" type="button" data-copy-code>Copy</button>'


def one_block(token: Token) -> str:
    language, options = fence_options(token.info)
    label = options.get("title") or LANGUAGES.get(language, "")
    return (
        f'<div class="code"><div class="code-head"><span>{escape(label)}</span>{COPY}</div>'
        f"<pre><code>{code_html(token.content, language)}</code></pre></div>\n"
    )


def tabbed_blocks(tokens: list[Token], number: int) -> str:
    """Code blocks that follow each other, each with a `tab`: one block, and a tab for each. The
    browser shows the same tab in every block of the site (`docs.js`)."""
    heads, panels = [], []
    for index, token in enumerate(tokens):
        language, options = fence_options(token.info)
        tab, on = escape(options["tab"], quote=True), index == 0
        ids = f'id="tab-{number}-{index}" aria-controls="code-{number}-{index}"'
        heads.append(
            f'<button type="button" role="tab" {ids} data-tab="{tab}" '
            f'aria-selected="{"true" if on else "false"}">{tab}</button>'
        )
        title = options.get("title")
        name = f'<div class="code-file">{escape(title)}</div>' if title else ""
        panels.append(
            f'<div class="panel{" on" if on else ""}" role="tabpanel" id="code-{number}-{index}" '
            f'aria-labelledby="tab-{number}-{index}" data-tab="{tab}">{name}'
            f"<pre><code>{code_html(token.content, language)}</code></pre></div>"
        )
    return (
        f'<div class="code tabbed"><div class="code-head"><div class="code-tabs" role="tablist">'
        f"{''.join(heads)}</div>{COPY}</div>{''.join(panels)}</div>\n"
    )


def _render_fence(
    self: object, tokens: Sequence[Token], idx: int, options: Any, env: MutableMapping[str, Any]
) -> str:
    token = tokens[idx]
    if "tabs" in token.meta:
        return tabbed_blocks(token.meta["tabs"], token.meta["number"])
    return "" if token.meta.get("in_tabs") else one_block(token)


def _markdown() -> MarkdownIt:
    md = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    # A page is text that you wrote, and a `<placeholder>` in it is text too.
    md.options["html"] = False
    md.add_render_rule("fence", _render_fence)
    md.add_render_rule("table_open", lambda *_: '<div class="docs-table"><table>\n')
    md.add_render_rule("table_close", lambda *_: "</table></div>\n")
    return md


MARKDOWN = _markdown()


# One page


def group_tabs(tokens: list[Token]) -> None:
    number, index = 0, 0
    while index < len(tokens):
        run = []
        while index < len(tokens) and tokens[index].type == "fence":
            if "tab" not in fence_options(tokens[index].info)[1]:
                break
            run.append(tokens[index])
            index += 1
        if run:
            number += 1
            for token in run:
                token.meta["in_tabs"] = True
            run[0].meta.update(tabs=run, number=number)
        else:
            index += 1


def mark_cards(tokens: list[Token]) -> list[Token]:
    """The list after `<!-- cards -->` is shown as cards: `- [Title](page.md): what it holds`."""
    kept: list[Token] = []
    index = 0
    while index < len(tokens):
        if (
            tokens[index].type == "paragraph_open"
            and tokens[index + 1].content.strip() == CARDS
            and index + 3 < len(tokens)
            and tokens[index + 3].type == "bullet_list_open"
        ):
            index += 3
            tokens[index].attrSet("class", "cards")
            depth = 0
            while True:
                token = tokens[index]
                depth += token.nesting
                if token.type == "inline":
                    closes = [
                        n for n, c in enumerate(token.children or []) if c.type == "link_close"
                    ]
                    after = (token.children or [])[closes[0] + 1 :] if closes else []
                    if after and after[0].type == "text":
                        after[0].content = after[0].content.removeprefix(":").lstrip()
                kept.append(token)
                index += 1
                if depth == 0:
                    break
            continue
        kept.append(tokens[index])
        index += 1
    return kept


def resolve(file: str, href: str) -> tuple[str, str] | None:
    """The page and the anchor that a link names, or None for a link out of the docs."""
    parts = urlsplit(href)
    if parts.scheme or parts.netloc or parts.path.startswith("/"):
        return None
    if not parts.path:
        return (file, parts.fragment)
    return (normpath(f"{dirname(file)}/{parts.path}".lstrip("/")), parts.fragment)


def render(file: str, markdown: str, nav_title: str | None = None) -> Page:
    tokens = mark_cards(MARKDOWN.parse(markdown))
    group_tabs(tokens)

    title, description = "", ""
    body: list[Token] = []
    headings: list[Heading] = []
    links: list[tuple[str, str]] = []
    seen: dict[str, int] = {}
    anchors: set[str] = set()
    sections: list[Section] = []
    heading, text = Heading(1, "", ""), [""]

    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.type == "heading_open":
            words = plain(tokens[index + 1])
            level = int(token.tag[1])
            anchor = slug(words)
            count = seen.get(anchor, 0)
            seen[anchor] = count + 1
            if count:
                anchor = f"{anchor}-{count}"
            anchors.add(anchor)
            if level == 1 and not title:
                # The frame shows the title, so it is not in the body.
                title = words
                heading = Heading(1, "", words)
                index += 3
                continue
            sections.append(
                Section(heading.id, heading.text, " ".join(text).strip()[:_SEARCH_CHARS])
            )
            heading, text = Heading(level, anchor, words), []
            headings.append(heading)
            token.attrSet("id", anchor)
        elif token.type == "blockquote_open":
            first = next(t for t in tokens[index:] if t.type == "inline")
            kind = "warning" if _WARNING.match(first.content) else "note"
            token.attrSet("class", f"callout {kind}")
        elif token.type == "inline":
            words = plain(token)
            if tokens[index - 1].type != "heading_open":
                text.append(words)
                if title and not description and tokens[index - 1].type == "paragraph_open":
                    description = words
            for child in token.children or []:
                if child.type == "link_open":
                    href = str(child.attrGet("href") or "")
                    target = resolve(file, href)
                    if target:
                        links.append(target)
                        if not href.startswith("#"):
                            anchor = f"#{target[1]}" if target[1] else ""
                            child.attrSet("href", url_of(target[0]) + anchor)
        elif token.type == "fence":
            text.append(token.content)
        body.append(token)
        index += 1
    sections.append(Section(heading.id, heading.text, " ".join(text).strip()[:_SEARCH_CHARS]))

    if not title:
        raise ValueError(f"docs/{file} has no title: start it with `# Title`")
    return Page(
        file=file,
        title=title,
        nav_title=nav_title or title,
        description=description,
        markdown=markdown,
        html=MARKDOWN.renderer.render(body, MARKDOWN.options, {}),
        headings=tuple(h for h in headings if h.level in (2, 3)),
        sections=tuple(sections),
        links=tuple(links),
        anchors=frozenset(anchors),
    )


# The folder


def load(folder: Path) -> Docs:
    """Every page that `nav.toml` names. A page that does not exist stops the start; a broken link
    is a problem in the list, and the site runs."""
    nav = tomllib.loads((folder / "nav.toml").read_text(encoding="utf-8"))

    def page_of(entry: str | dict[str, str]) -> Page:
        file = entry if isinstance(entry, str) else entry["file"]
        nav_title = None if isinstance(entry, str) else entry.get("title")
        path = folder / file
        if not path.is_file():
            raise ValueError(f"docs/nav.toml names {file}, and there is no such file")
        return render(file, path.read_text(encoding="utf-8"), nav_title)

    docs = Docs(
        tuple(
            Tab(
                tab["title"],
                tuple(
                    Group(group["title"], tuple(page_of(entry) for entry in group["pages"]))
                    for group in tab["group"]
                ),
            )
            for tab in nav["tab"]
        )
    )
    for tab in docs.tabs:
        pages = tab.pages
        for group in tab.groups:
            for page in group.pages:
                at = pages.index(page)
                docs.places[page.url] = Place(
                    page=page,
                    tab=tab,
                    group=group,
                    previous=pages[at - 1] if at else None,
                    next=pages[at + 1] if at + 1 < len(pages) else None,
                )
    docs.problems = list(_problems(folder, docs))
    return docs


def _problems(folder: Path, docs: Docs) -> Iterator[str]:
    by_file = {page.file: page for page in docs.pages}
    if len(by_file) != len(docs.pages):
        yield "nav.toml names a page twice"
    for path in sorted(folder.rglob("*.md")):
        file = path.relative_to(folder).as_posix()
        if file not in by_file:
            yield f"{file} is not in nav.toml, so nobody finds it"
    for page in docs.pages:
        for file, anchor in page.links:
            if file not in by_file:
                yield f"{page.file} links to {file}, and there is no such page"
            elif anchor and anchor not in by_file[file].anchors:
                yield f"{page.file} links to {file}#{anchor}, and there is no such heading"


def main() -> None:
    problems = load(Path(sys.argv[1])).problems
    for problem in problems:
        sys.stderr.write(problem + "\n")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
