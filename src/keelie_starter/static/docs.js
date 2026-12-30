// The documentation pages: code tabs, copy buttons, the menu on a phone, "On this page" and search.
// Every page is complete without it.
(function () {
  "use strict";
  const one = (id) => document.getElementById(id);
  const all = (selector, root) => Array.from((root || document).querySelectorAll(selector));

  // A reader picks a language once. Every block that has it shows it, on every page.
  const CHOICE = "docs-tab";
  function show(block, name) {
    if (!all("[role=tab]", block).some((tab) => tab.dataset.tab === name)) return;
    all("[role=tab]", block).forEach((tab) => {
      const on = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
    });
    all(".panel", block).forEach((panel) => panel.classList.toggle("on", panel.dataset.tab === name));
  }
  function choose(name, block) {
    // The blocks above may change their height. Keep the one the reader clicked where it is.
    const before = block.getBoundingClientRect().top;
    all(".tabbed").forEach((each) => show(each, name));
    window.scrollBy({ top: block.getBoundingClientRect().top - before, behavior: "instant" });
    try { localStorage.setItem(CHOICE, name); } catch (e) { /* private mode */ }
  }
  let chosen = null;
  try { chosen = localStorage.getItem(CHOICE); } catch (e) { /* private mode */ }
  all(".tabbed").forEach((block) => {
    const tabs = all("[role=tab]", block);
    show(block, tabs[0].dataset.tab);
    if (chosen) show(block, chosen);
    tabs.forEach((tab, index) => {
      tab.addEventListener("click", () => choose(tab.dataset.tab, block));
      tab.addEventListener("keydown", (event) => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
        if (!step) return;
        const next = tabs[(index + step + tabs.length) % tabs.length];
        choose(next.dataset.tab, block);
        next.focus();
      });
    });
  });

  function said(button, text) {
    const was = button.dataset.was || button.textContent;
    button.dataset.was = was;
    button.textContent = text;
    setTimeout(() => { button.textContent = was; }, 1500);
  }
  all("[data-copy-code]").forEach((button) => {
    button.addEventListener("click", () => {
      const block = button.closest(".code");
      const code = block.querySelector(".panel.on pre") || block.querySelector("pre");
      navigator.clipboard.writeText(code.textContent.trimEnd()).then(() => said(button, "Copied"));
    });
  });
  const copyPage = one("docs-copy");
  copyPage.addEventListener("click", () => {
    fetch(copyPage.dataset.markdown)
      .then((answer) => answer.text())
      .then((text) => navigator.clipboard.writeText(text))
      .then(() => said(copyPage, "Copied"));
  });

  const menu = one("docs-menu");
  menu.addEventListener("click", () => {
    menu.setAttribute("aria-expanded", String(one("docs-side").classList.toggle("open")));
  });
  const here = document.querySelector(".docs-side [aria-current]");
  if (here && here.offsetTop > window.innerHeight - 200) {
    one("docs-side").scrollTop = here.offsetTop - 200;
  }

  // "On this page": the last heading above the reading line.
  const links = all(".docs-toc a");
  const heads = links.map((link) => one(decodeURIComponent(link.hash.slice(1))));
  function mark() {
    let at = 0;
    heads.forEach((head, index) => { if (head && head.getBoundingClientRect().top < 160) at = index; });
    // The last sections can be too short to reach that line.
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2) at = links.length - 1;
    links.forEach((link, index) => link.classList.toggle("on", index === at));
  }
  if (links.length) {
    mark();
    document.addEventListener("scroll", mark, { passive: true });
  }

  // Search. The index is fetched the first time a reader opens it.
  const dialog = one("docs-search");
  const query = one("docs-query");
  const results = one("docs-results");
  let rows = null;
  function openSearch() {
    if (dialog.open) return;
    dialog.showModal();
    query.select();
    if (rows) return;
    rows = [];
    fetch("/docs/search.json").then((answer) => answer.json()).then((found) => {
      rows = found.map((row) => ({
        ...row,
        words: { page: row.page.toLowerCase(), title: row.title.toLowerCase(), text: row.text.toLowerCase() },
      }));
      search();
    }).catch(() => { rows = null; say("The search did not load. Try again."); });
  }
  function say(text) {
    const line = document.createElement("p");
    line.textContent = text;
    results.replaceChildren(line);
  }
  function score(row, words) {
    let total = 0;
    for (const word of words) {
      let points = 0;
      if (row.words.title.includes(word)) points += row.words.title.startsWith(word) ? 14 : 10;
      if (row.words.page.includes(word)) points += 5;
      if (row.words.text.includes(word)) points += 2;
      if (!points) return 0;
      total += points;
    }
    if (row.title === row.page) total += 3;
    return total;
  }
  // Text only, never HTML: the words come from the pages and from the reader.
  function marked(text, words) {
    const span = document.createElement("span");
    span.className = "bit";
    const lower = text.toLowerCase();
    const first = Math.min(...words.map((word) => lower.indexOf(word)).filter((at) => at >= 0), text.length);
    let rest = text.slice(first < text.length ? Math.max(0, first - 30) : 0).slice(0, 160);
    while (rest) {
      const low = rest.toLowerCase();
      const hits = words.map((word) => [low.indexOf(word), word]).filter(([at]) => at >= 0);
      if (!hits.length) break;
      const [at, word] = hits.sort((a, b) => a[0] - b[0])[0];
      const hit = document.createElement("mark");
      hit.textContent = rest.slice(at, at + word.length);
      span.append(rest.slice(0, at), hit);
      rest = rest.slice(at + word.length);
    }
    span.append(rest);
    return span;
  }
  function search() {
    const words = query.value.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) { results.replaceChildren(); return; }
    const found = (rows || [])
      .map((row) => [score(row, words), row])
      .filter(([points]) => points)
      .sort((a, b) => b[0] - a[0])
      .slice(0, 12);
    if (!found.length) { say("Nothing found."); return; }
    results.replaceChildren(...found.map(([, row], index) => {
      const link = document.createElement("a");
      link.href = row.url;
      if (!index) link.className = "on";
      const where = document.createElement("span");
      where.className = "where";
      where.textContent = row.title === row.page ? row.in : `${row.in} / ${row.page}`;
      const title = document.createElement("strong");
      title.textContent = row.title;
      link.append(where, title, marked(row.text, words));
      return link;
    }));
  }
  one("docs-find-open").addEventListener("click", openSearch);
  query.addEventListener("input", search);
  results.addEventListener("click", (event) => { if (event.target.closest("a")) dialog.close(); });
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener("keydown", (event) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    const found = all("a", results);
    if (!found.length || (!step && event.key !== "Enter")) return;
    const at = found.findIndex((link) => link.classList.contains("on"));
    event.preventDefault();
    if (event.key === "Enter") { found[Math.max(at, 0)].click(); return; }
    const next = found[(at + step + found.length) % found.length];
    found.forEach((link) => link.classList.toggle("on", link === next));
    next.scrollIntoView({ block: "nearest" });
  });
  document.addEventListener("keydown", (event) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    const shortcut = (event.key === "k" && (event.metaKey || event.ctrlKey)) || (event.key === "/" && !typing);
    if (!shortcut) return;
    event.preventDefault();
    openSearch();
  });
})();
