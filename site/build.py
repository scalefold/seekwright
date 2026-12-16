#!/usr/bin/env python3
"""Zero-dependency static site and docs generator for seekwright.dev.

Reads canonical Markdown docs directly from docs/ and lib/caps/README.md so the
website never drifts from the repository. Outputs a self-contained static site
into site/dist/ ready for GitHub Pages.
"""

from __future__ import annotations

import html
import json
import posixpath
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_ROOT = REPO_ROOT / "site"
STATIC_DIR = SITE_ROOT / "static"
DIST_DIR = SITE_ROOT / "dist"
GITHUB_REPO = "https://github.com/scalefold/seekwright"


@dataclass(frozen=True)
class DocPage:
    slug: str
    title: str
    section: str
    source: str  # repo-relative path
    summary: str


DOC_PAGES: list[DocPage] = [
    DocPage(
        slug="vision",
        title="Vision & Non-Goals",
        section="Start",
        source="docs/vision.md",
        summary="Product scope, precedence rules, and what seekwright deliberately refuses to do.",
    ),
    DocPage(
        slug="configuration",
        title="Configuration",
        section="Configure & Run",
        source="docs/configuration.md",
        summary="Config files, environment variables, CLI flags, and --check exit codes.",
    ),
    DocPage(
        slug="reference-config",
        title="Config Reference",
        section="Configure & Run",
        source="docs/reference-config.md",
        summary="Complete annotated config.toml reference for all providers and options.",
    ),
    DocPage(
        slug="deploying",
        title="Deploying",
        section="Configure & Run",
        source="docs/deploying.md",
        summary="Stdio, single-container HTTP proxy, and two-role Docker Compose topologies.",
    ),
    DocPage(
        slug="container",
        title="Container Contract",
        section="Configure & Run",
        source="docs/container.md",
        summary="OCI image structure, labels, health checks, and runtime guarantees.",
    ),
    DocPage(
        slug="architecture",
        title="Architecture",
        section="Security & Design",
        source="docs/architecture.md",
        summary="Module map, adapter layout, and library boundaries.",
    ),
    DocPage(
        slug="capabilities",
        title="Capability Grants",
        section="Security & Design",
        source="lib/caps/README.md",
        summary="Compile-time mcp-caps authority model and factory grant construction.",
    ),
    DocPage(
        slug="egress",
        title="Outbound Egress",
        section="Security & Design",
        source="docs/egress.md",
        summary="Every outbound endpoint seekwright contacts and how Policy_net constrains it.",
    ),
    DocPage(
        slug="privacy",
        title="Privacy & Disk",
        section="Security & Design",
        source="docs/privacy.md",
        summary="Zero disk writes by default, stderr-only structured logs, and no query corpus.",
    ),
    DocPage(
        slug="distribution",
        title="Distribution",
        section="Release & Verify",
        source="docs/distribution.md",
        summary="Static Linux/macOS binaries, GHCR images, checksums, and release channels.",
    ),
    DocPage(
        slug="testing",
        title="Testing & Gates",
        section="Release & Verify",
        source="docs/testing.md",
        summary="Unit suites, golden pins, and the local verification gate.",
    ),
    DocPage(
        slug="live-tests",
        title="Live Tests",
        section="Release & Verify",
        source="docs/live-tests.md",
        summary="Recorded live provider verification and the seekwright-live harness.",
    ),
]

SOURCE_TO_SLUG = {page.source: page.slug for page in DOC_PAGES}


def slugify(text: str) -> str:
    clean = re.sub(r"`([^`]*)`", r"\1", text)
    clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", clean)
    clean = re.sub(r"<[^>]+>", "", clean)
    clean = clean.lower().strip()
    clean = re.sub(r"[^a-z0-9\s-]", "", clean)
    clean = re.sub(r"\s+", "-", clean)
    clean = re.sub(r"-+", "-", clean).strip("-")
    return clean or "section"


def strip_markdown(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", text)
    text = re.sub(r"[#>*~|]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def rewrite_link(href: str, source_path: str) -> str:
    href = href.strip()
    if not href or href.startswith(("#", "http://", "https://", "mailto:")):
        return href

    path_part, _, frag = href.partition("#")
    if not path_part:
        return f"#{frag}"

    base_dir = posixpath.dirname(source_path)
    resolved = posixpath.normpath(posixpath.join(base_dir, path_part))
    if resolved.startswith("../"):
        return href

    if resolved in SOURCE_TO_SLUG:
        target = f"/docs/{SOURCE_TO_SLUG[resolved]}/"
        return f"{target}#{frag}" if frag else target

    # Link to repository file or directory on GitHub
    is_dir = path_part.endswith("/") or (REPO_ROOT / resolved).is_dir()
    kind = "tree" if is_dir else "blob"
    url = f"{GITHUB_REPO}/{kind}/main/{resolved}"
    return f"{url}#{frag}" if frag else url


def render_inline(text: str, source_path: str) -> str:
    code_tokens: list[str] = []

    def stash_code(match: re.Match[str]) -> str:
        code_tokens.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00CODE{len(code_tokens) - 1}\x00"

    # Protect inline code first
    text = re.sub(r"`([^`]+)`", stash_code, text)
    text = html.escape(text, quote=False)

    # Links [label](href)
    def repl_link(match: re.Match[str]) -> str:
        label = match.group(1)
        href = html.unescape(match.group(2))
        url = rewrite_link(href, source_path)
        ext = ' target="_blank" rel="noreferrer"' if url.startswith(("http://", "https://")) else ""
        return f'<a href="{html.escape(url, quote=True)}"{ext}>{label}</a>'

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", repl_link, text)

    # Bold, italic, strikethrough (avoid matching underscores inside snake_case identifiers)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"~~([^~]+)~~", r"<del>\1</del>", text)

    for idx, code_html in enumerate(code_tokens):
        text = text.replace(f"\x00CODE{idx}\x00", code_html)

    return text


def is_table_sep(line: str) -> bool:
    stripped = line.strip()
    if "|" not in stripped:
        return False
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells)


def split_table_row(line: str) -> list[str]:
    stripped = line.strip().strip("|")
    return [c.strip() for c in re.split(r"(?<!\\)\|", stripped)]


def render_markdown(md_text: str, source_path: str) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    """Render GFM Markdown to HTML.

    Returns (html_body, toc_entries, search_sections).
    """
    lines = md_text.splitlines()
    out: list[str] = []
    toc: list[dict[str, str]] = []
    sections: list[dict[str, str]] = []
    used_ids: dict[str, int] = {}

    cur_heading = ""
    cur_anchor = ""
    cur_buf: list[str] = []

    def flush_section() -> None:
        if cur_buf:
            sections.append(
                {
                    "heading": cur_heading,
                    "anchor": cur_anchor,
                    "text": strip_markdown(" ".join(cur_buf)),
                }
            )
            cur_buf.clear()

    def unique_id(raw: str) -> str:
        base = slugify(raw)
        count = used_ids.get(base, 0)
        used_ids[base] = count + 1
        return base if count == 0 else f"{base}-{count}"

    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        fence_match = re.match(r"^(`{3,}|~{3,})\s*([a-zA-Z0-9_+-]*)\s*$", stripped)
        if fence_match:
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            lang = fence_match.group(2) or "text"
            i += 1
            code_lines: list[str] = []
            while i < n and not re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$", lines[i].strip()):
                code_lines.append(lines[i])
                i += 1
            i += 1  # consume closing fence
            code_escaped = html.escape("\n".join(code_lines))
            out.append(
                '<div class="code-wrap">'
                f'<div class="code-wrap-head"><span>{html.escape(lang)}</span>'
                '<button class="copy-btn code-copy-btn" type="button">Copy</button></div>'
                f"<pre><code>{code_escaped}</code></pre>"
                "</div>"
            )
            continue

        # Headings
        head_match = re.match(r"^(#{1,4})\s+(.+?)\s*#*\s*$", stripped)
        if head_match:
            level = len(head_match.group(1))
            raw_title = head_match.group(2)
            hid = unique_id(raw_title)
            rendered = render_inline(raw_title, source_path)
            if level in (2, 3):
                flush_section()
                cur_heading = strip_markdown(raw_title)
                cur_anchor = hid
                toc.append({"level": f"h{level}", "id": hid, "text": cur_heading})
            out.append(f'<h{level} id="{hid}">{rendered}</h{level}>')
            i += 1
            continue

        # Horizontal rule
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            out.append("<hr />")
            i += 1
            continue

        # Table
        if "|" in line and i + 1 < n and is_table_sep(lines[i + 1]):
            headers = split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(split_table_row(lines[i]))
                i += 1
            th_html = "".join(f"<th>{render_inline(c, source_path)}</th>" for c in headers)
            tr_html = []
            for row in rows:
                padded = row + [""] * max(0, len(headers) - len(row))
                tds = "".join(f"<td>{render_inline(c, source_path)}</td>" for c in padded[: len(headers)])
                tr_html.append(f"<tr>{tds}</tr>")
                cur_buf.append(" ".join(row))
            out.append(
                '<div class="table-wrap"><table>'
                f"<thead><tr>{th_html}</tr></thead>"
                f"<tbody>{''.join(tr_html)}</tbody>"
                "</table></div>"
            )
            continue

        # Blockquote
        if stripped.startswith(">"):
            bq_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                bq_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            bq_text = " ".join(x.strip() for x in bq_lines if x.strip())
            cur_buf.append(bq_text)
            out.append(f"<blockquote><p>{render_inline(bq_text, source_path)}</p></blockquote>")
            continue

        # Unordered or ordered list
        ul_match = re.match(r"^\s*[-*+]\s+(.+)$", line)
        ol_match = re.match(r"^\s*\d+\.\s+(.+)$", line)
        if ul_match or ol_match:
            tag = "ul" if ul_match else "ol"
            item_pat = r"^\s*[-*+]\s+(.+)$" if ul_match else r"^\s*\d+\.\s+(.+)$"
            items: list[str] = []
            while i < n:
                m = re.match(item_pat, lines[i])
                if m:
                    items.append(m.group(1).strip())
                    i += 1
                elif lines[i].startswith(("  ", "\t")) and lines[i].strip() and items:
                    items[-1] += " " + lines[i].strip()
                    i += 1
                else:
                    break
            li_html = []
            for item in items:
                cur_buf.append(item)
                li_html.append(f"<li>{render_inline(item, source_path)}</li>")
            out.append(f"<{tag}>{''.join(li_html)}</{tag}>")
            continue

        # Paragraph
        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            s = cur.strip()
            if (
                not s
                or re.match(r"^(`{3,}|~{3,})", s)
                or re.match(r"^#{1,4}\s+", s)
                or re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s)
                or s.startswith(">")
                or re.match(r"^\s*[-*+]\s+", cur)
                or re.match(r"^\s*\d+\.\s+", cur)
                or ("|" in cur and i + 1 < n and is_table_sep(lines[i + 1]))
            ):
                break
            para_lines.append(s)
            i += 1
        para_text = " ".join(para_lines)
        cur_buf.append(para_text)
        out.append(f"<p>{render_inline(para_text, source_path)}</p>")

    flush_section()
    return "\n".join(out), toc, sections


def build_sidebar(active_slug: str | None) -> str:
    groups: list[tuple[str, list[DocPage]]] = []
    seen: dict[str, list[DocPage]] = {}
    for page in DOC_PAGES:
        if page.section not in seen:
            seen[page.section] = []
            groups.append((page.section, seen[page.section]))
        seen[page.section].append(page)

    parts = [
        '<div class="sidebar-group">'
        '<div class="sidebar-group-title">Documentation</div>'
        '<ul class="sidebar-list">'
        f'<li><a class="sidebar-link{" active" if active_slug is None else ""}" href="/docs/">Overview</a></li>'
        "</ul></div>"
    ]

    for section_name, pages in groups:
        items = []
        for p in pages:
            cls = "sidebar-link active" if p.slug == active_slug else "sidebar-link"
            items.append(f'<li><a class="{cls}" href="/docs/{p.slug}/">{html.escape(p.title)}</a></li>')
        parts.append(
            '<div class="sidebar-group">'
            f'<div class="sidebar-group-title">{html.escape(section_name)}</div>'
            f'<ul class="sidebar-list">{"".join(items)}</ul>'
            "</div>"
        )
    return "".join(parts)


def build_toc(toc: list[dict[str, str]]) -> str:
    if not toc:
        return ""
    items = []
    for entry in toc:
        cls = "toc-link toc-h3" if entry["level"] == "h3" else "toc-link"
        items.append(f'<li><a class="{cls}" href="#{entry["id"]}">{html.escape(entry["text"])}</a></li>')
    return (
        '<aside class="docs-toc" aria-label="On this page">'
        '<div class="toc-title">On this page</div>'
        f'<ul class="toc-list">{"".join(items)}</ul>'
        "</aside>"
    )


def build_pager(index: int | None) -> str:
    if index is None:
        first = DOC_PAGES[0]
        return (
            '<nav class="doc-pager" aria-label="Pagination">'
            f'<a class="pager-card pager-next" href="/docs/{first.slug}/">'
            '<span class="pager-dir">Next →</span>'
            f'<span class="pager-title">{html.escape(first.title)}</span>'
            "</a></nav>"
        )

    parts = ['<nav class="doc-pager" aria-label="Pagination">']
    if index > 0:
        prev_p = DOC_PAGES[index - 1]
        parts.append(
            f'<a class="pager-card" href="/docs/{prev_p.slug}/">'
            '<span class="pager-dir">← Previous</span>'
            f'<span class="pager-title">{html.escape(prev_p.title)}</span>'
            "</a>"
        )
    if index + 1 < len(DOC_PAGES):
        next_p = DOC_PAGES[index + 1]
        parts.append(
            f'<a class="pager-card pager-next" href="/docs/{next_p.slug}/">'
            '<span class="pager-dir">Next →</span>'
            f'<span class="pager-title">{html.escape(next_p.title)}</span>'
            "</a>"
        )
    parts.append("</nav>")
    return "".join(parts)


def render_doc_shell(
    *,
    title: str,
    description: str,
    active_slug: str | None,
    source_path: str | None,
    body_html: str,
    toc_html: str,
    pager_html: str,
) -> str:
    sidebar_html = build_sidebar(active_slug)
    edit_link = (
        f'<a href="{GITHUB_REPO}/blob/main/{source_path}" target="_blank" rel="noreferrer">{source_path} ↗</a>'
        if source_path
        else '<a href="https://github.com/scalefold/seekwright" target="_blank" rel="noreferrer">github.com/scalefold/seekwright ↗</a>'
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)} | seekwright docs</title>
  <meta name="description" content="{html.escape(description)}" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet" />
  <link rel="stylesheet" href="/styles.css" />
  <script>
    (() => {{
      const t = localStorage.getItem("sw-theme");
      if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
    }})();
  </script>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="/" aria-label="scalefold seekwright">
        <svg class="brand-mark" width="18" height="18" viewBox="0 0 18 18" fill="none" aria-hidden="true">
          <path d="M2 5.5L9 2L16 5.5V12.5L9 16L2 12.5V5.5Z" stroke="currentColor" stroke-width="1.35" />
          <path d="M2 5.5L9 9L16 5.5M9 9V16" stroke="currentColor" stroke-width="1.35" />
        </svg>
        <span class="brand-org">scalefold</span>
        <span class="brand-slash">/</span>
        <span class="brand-name">seekwright</span>
        <span class="brand-ver">0.2</span>
      </a>

      <nav class="nav" aria-label="Primary">
        <a href="/search/">Search</a>
        <a href="/fetch/">Fetch</a>
        <a class="nav-active" href="/docs/">Docs</a>
        <a href="https://github.com/scalefold/seekwright/releases" target="_blank" rel="noreferrer">Releases</a>
        <a class="nav-cta" href="https://github.com/scalefold/seekwright" target="_blank" rel="noreferrer">GitHub ↗</a>
        <button class="search-trigger" id="search-trigger" type="button" aria-label="Search docs">
          <span>Search</span><kbd>⌘K</kbd>
        </button>
        <button class="theme-btn" id="theme-toggle" type="button" aria-label="Theme: system" title="Theme: system (click to switch)">◐</button>
      </nav>
    </div>
  </header>

  <div class="docs-layout">
    <aside class="docs-sidebar" id="docs-sidebar" aria-label="Documentation navigation">
      {sidebar_html}
    </aside>

    <main class="docs-main">
      <div class="doc-meta-bar">
        <button class="mobile-menu-btn" id="mobile-menu-btn" type="button" aria-expanded="false">☰ Menu</button>
        <span>{edit_link}</span>
      </div>
      <article class="prose">
        {body_html}
      </article>
      {pager_html}
    </main>

    {toc_html}
  </div>

  <div class="search-backdrop" id="search-backdrop" role="dialog" aria-modal="true" aria-label="Search documentation">
    <div class="search-modal">
      <div class="search-input-wrap">
        <input class="search-input" id="search-input" type="search" placeholder="Search documentation..." autocomplete="off" />
      </div>
      <div class="search-results" id="search-results"></div>
    </div>
  </div>

  <footer class="footer">
    <div class="footer-inner">
      <div class="footer-left">
        <span class="footer-org">scalefold</span>
        <span class="footer-dot">·</span>
        <span>seekwright</span>
        <span class="footer-dot">·</span>
        <span>Apache-2.0</span>
      </div>
      <div class="footer-links">
        <a href="/">Home</a>
        <a href="/docs/vision/">Vision</a>
        <a href="/docs/deploying/">Deploying</a>
        <a href="/docs/privacy/">Privacy</a>
        <a href="https://github.com/scalefold/seekwright" target="_blank" rel="noreferrer">GitHub ↗</a>
      </div>
    </div>
  </footer>

  <script src="/docs.js"></script>
</body>
</html>
"""


def build_docs_home() -> str:
    cards = []
    for p in DOC_PAGES:
        cards.append(
            f'<a class="docs-home-card" href="/docs/{p.slug}/">'
            f"<h3>{html.escape(p.title)}</h3>"
            f"<p>{html.escape(p.summary)}</p>"
            "</a>"
        )

    body = (
        "<h1>seekwright documentation</h1>"
        "<p><code>seekwright</code> is a local MCP and HTTP web search gateway built as a single static OCaml binary, exposing three tools — <code>search</code> (across 18 upstream APIs), direct SSRF-checked <code>fetch</code>, and opt-in grounded <code>answer</code>. "
        "Every page below is rendered directly from the canonical Markdown files in the repository.</p>"
        f'<div class="docs-home-grid">{"".join(cards)}</div>'
    )
    return render_doc_shell(
        title="Documentation",
        description="Complete documentation for seekwright: a local MCP and HTTP web search gateway for agents.",
        active_slug=None,
        source_path=None,
        body_html=body,
        toc_html="",
        pager_html=build_pager(None),
    )


def main() -> None:
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    # Copy static files (landing page, assets, and clean-URL editorial pages)
    editorial_pages = {"search.html": "search", "fetch.html": "fetch"}
    for item in STATIC_DIR.iterdir():
        if item.name in editorial_pages:
            slug = editorial_pages[item.name]
            out_dir = DIST_DIR / slug
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, out_dir / "index.html")
            continue
        dest = DIST_DIR / item.name
        if item.is_dir():
            shutil.copytree(item, dest)
        else:
            shutil.copy2(item, dest)

    # GitHub Pages markers
    shutil.copy2(SITE_ROOT / "CNAME", DIST_DIR / "CNAME")
    (DIST_DIR / ".nojekyll").write_text("", encoding="utf-8")

    # Docs home
    docs_dir = DIST_DIR / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "index.html").write_text(build_docs_home(), encoding="utf-8")

    # Render each canonical doc page & build search index
    search_index: list[dict[str, str]] = [
        {
            "title": "search tool",
            "section": "Tools",
            "url": "/search/",
            "anchor": "",
            "snippet": "One normalized search tool across 18 providers with $0 keyless defaults and zero silent billing.",
            "text": "search tool exa:free parallel:free freeserp searxng providers keyless billing mode free attribution notice",
        },
        {
            "title": "fetch tool",
            "section": "Tools",
            "url": "/fetch/",
            "anchor": "",
            "snippet": "SSRF-checked URL extraction for HTML, JSON, JSONL, CSV, TSV, Markdown, and plain text.",
            "text": "fetch tool Policy_net SSRF mcp-caps structure path query offset HTML JSON JSONL CSV TSV Markdown PDF",
        },
    ]

    for idx, page in enumerate(DOC_PAGES):
        src_file = REPO_ROOT / page.source
        if not src_file.exists():
            raise FileNotFoundError(f"Missing doc source: {src_file}")

        md_text = src_file.read_text(encoding="utf-8")
        body_html, toc, sections = render_markdown(md_text, page.source)

        page_dir = docs_dir / page.slug
        page_dir.mkdir(parents=True, exist_ok=True)
        page_html = render_doc_shell(
            title=page.title,
            description=page.summary,
            active_slug=page.slug,
            source_path=page.source,
            body_html=body_html,
            toc_html=build_toc(toc),
            pager_html=build_pager(idx),
        )
        (page_dir / "index.html").write_text(page_html, encoding="utf-8")

        url = f"/docs/{page.slug}/"
        search_index.append(
            {
                "title": page.title,
                "section": page.section,
                "url": url,
                "anchor": "",
                "snippet": page.summary,
                "text": f"{page.title} {page.summary}",
            }
        )
        for sec in sections:
            if not sec["heading"]:
                continue
            snippet = sec["text"][:150].strip()
            if len(sec["text"]) > 150:
                snippet += "…"
            search_index.append(
                {
                    "title": sec["heading"],
                    "section": page.title,
                    "url": url,
                    "anchor": sec["anchor"],
                    "snippet": snippet or page.summary,
                    "text": f"{sec['heading']} {sec['text'][:600]}",
                }
            )

    (DIST_DIR / "search-index.json").write_text(
        json.dumps(search_index, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    sitemap_urls = [
        "https://seekwright.dev/",
        "https://seekwright.dev/search/",
        "https://seekwright.dev/fetch/",
        "https://seekwright.dev/docs/",
        *(f"https://seekwright.dev/docs/{page.slug}/" for page in DOC_PAGES),
    ]
    sitemap_entries = "\n".join(f"  <url><loc>{url}</loc></url>" for url in sitemap_urls)
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{sitemap_entries}\n"
        "</urlset>\n"
    )
    (DIST_DIR / "sitemap.xml").write_text(sitemap_xml, encoding="utf-8")

    print(
        f"Built seekwright.dev into {DIST_DIR} "
        f"({len(DOC_PAGES)} doc pages, {len(search_index)} search entries, {len(sitemap_urls)} sitemap URLs)"
    )


if __name__ == "__main__":
    main()
