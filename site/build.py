#!/usr/bin/env python3
"""Zero-dependency static site, docs, and agent surface generator for seekwright.dev.

Reads canonical user/operator Markdown docs from docs/ and agent skills from
skills/ so the website never drifts from the repository. Outputs a
self-contained static site into site/dist/ ready for GitHub Pages.
"""

from __future__ import annotations

import argparse
import html
import json
import posixpath
import re
import shutil
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_ROOT = REPO_ROOT / "site"
STATIC_DIR = SITE_ROOT / "static"
DIST_DIR = SITE_ROOT / "dist"
SITE_ORIGIN = "https://seekwright.dev"
GITHUB_REPO = "https://github.com/scalefold/seekwright"

VERSION_PLACEHOLDER = "__SEEKWRIGHT_VERSION__"
MINOR_VERSION_PLACEHOLDER = "__SEEKWRIGHT_MINOR_VERSION__"
UNEXPANDED_PLACEHOLDER_RE = re.compile(r"(?:__SEEKWRIGHT_[A-Z0-9_]+__|\{\{SEEKWRIGHT_[A-Z0-9_]+\}\})")
HARDCODED_IMAGE_TAG_RE = re.compile(r"ghcr\.io/scalefold/seekwright:\d+\.\d+\.\d+")
HARDCODED_BRAND_VER_RE = re.compile(r'<span class="brand-ver">\d+\.\d+</span>')
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
TEMPLATE_TEXT_SUFFIXES = {".html", ".js", ".css", ".xml", ".txt", ".json", ".svg", ".md"}

# Single-pass pattern: match top-level inline code spans first so `[foo](bar)`
# inside backticks is skipped while links with code-formatted labels such as
# `[`configuration.md`](configuration.md)` are matched.
INLINE_CODE_OR_LINK_RE = re.compile(r"`[^`\n]+`|\[((?:`[^`\n]+`|[^\]`\n])+)\]\(([^)\s]+)\)")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")

FORBIDDEN_ENGINEERING_TOKENS: tuple[str, ...] = (
    "tools/surface.ml",
    "tools/surface.expected",
    "dune runtest",
    "Policy_net",
    "mcp-caps",
    "lib/caps/README.md",
    "docs/dev/",
)

PUBLISHED_SKILLS: tuple[str, ...] = (
    "skills/seekwright/SKILL.md",
    "skills/seekwright/scripts/seekwright.py",
    "skills/seekwright-deploy/SKILL.md",
)


@dataclass(frozen=True)
class DocPage:
    slug: str
    title: str
    section: str
    source: str  # repo-relative path
    summary: str


@dataclass(frozen=True)
class RedirectPage:
    slug: str
    title: str
    github_path: str

    @property
    def target_url(self) -> str:
        return f"{GITHUB_REPO}/blob/main/{self.github_path}"


DOC_PAGES: list[DocPage] = [
    DocPage(
        slug="vision",
        title="Vision & Non-Goals",
        section="Start",
        source="docs/vision.md",
        summary="Product scope, precedence rules, and what seekwright refuses to do.",
    ),
    DocPage(
        slug="distribution",
        title="Install & Releases",
        section="Start",
        source="docs/distribution.md",
        summary="Static Linux/macOS binaries, GHCR images, checksums, and release channels.",
    ),
    DocPage(
        slug="configuration",
        title="Configuration & CLI",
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
        title="Container Image",
        section="Configure & Run",
        source="docs/container.md",
        summary="Container image layout, mounts, health checks, and runtime contract.",
    ),
    DocPage(
        slug="egress",
        title="Outbound Egress",
        section="Security & Data",
        source="docs/egress.md",
        summary="Every outbound endpoint seekwright contacts and how outbound traffic is restricted.",
    ),
    DocPage(
        slug="privacy",
        title="Privacy, Storage & Metrics",
        section="Security & Data",
        source="docs/privacy.md",
        summary="Zero disk writes by default, stderr-only structured logs, and no query corpus.",
    ),
]

REDIRECT_PAGES: list[RedirectPage] = [
    RedirectPage(
        slug="architecture",
        title="Architecture",
        github_path="docs/dev/architecture.md",
    ),
    RedirectPage(
        slug="capabilities",
        title="Capability Grants",
        github_path="lib/caps/README.md",
    ),
    RedirectPage(
        slug="release-qa",
        title="Release QA",
        github_path="docs/dev/release-qa.md",
    ),
    RedirectPage(
        slug="testing",
        title="Testing & Gates",
        github_path="docs/dev/testing.md",
    ),
    RedirectPage(
        slug="live-tests",
        title="Live Tests",
        github_path="docs/dev/live-tests.md",
    ),
]

SOURCE_TO_SLUG = {page.source: page.slug for page in DOC_PAGES}


def load_version(repo_root: Path = REPO_ROOT) -> tuple[str, str]:
    dune_project = repo_root / "dune-project"
    if not dune_project.exists():
        raise FileNotFoundError(f"Missing version owner: {dune_project}")

    matches = re.findall(r"^\(version\s+([^\s)]+)\)\s*$", dune_project.read_text(encoding="utf-8"), re.MULTILINE)
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one (version ...) stanza in {dune_project}, found {len(matches)}")

    version = matches[0]
    semver_match = SEMVER_RE.fullmatch(version)
    if not semver_match:
        raise ValueError(f"Invalid semver version in {dune_project}: {version!r}")

    manifest_path = repo_root / ".release-please-manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_version = manifest.get(".")
        if manifest_version != version:
            raise ValueError(
                f"Version mismatch between {dune_project} ({version!r}) "
                f"and {manifest_path} ({manifest_version!r})"
            )

    minor_version = f"{semver_match.group(1)}.{semver_match.group(2)}"
    return version, minor_version


def render_template_text(text: str, replacements: dict[str, str]) -> str:
    for token, value in replacements.items():
        text = text.replace(token, value)
    return text


def copy_static_file(src: Path, dest: Path, replacements: dict[str, str]) -> None:
    if src.suffix.lower() in TEMPLATE_TEXT_SUFFIXES:
        rendered = render_template_text(src.read_text(encoding="utf-8"), replacements)
        dest.write_text(rendered, encoding="utf-8")
    else:
        shutil.copy2(src, dest)


def copy_static_tree(src_dir: Path, dest_dir: Path, replacements: dict[str, str]) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        dest = dest_dir / item.name
        if item.is_dir():
            copy_static_tree(item, dest, replacements)
        else:
            copy_static_file(item, dest, replacements)


def strip_fenced_code_blocks(md_text: str) -> str:
    kept: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in md_text.splitlines(keepends=True):
        if fence_len:
            if re.match(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$", line):
                fence_char = ""
                fence_len = 0
            continue
        m = FENCE_OPEN_RE.match(line)
        if m:
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            continue
        kept.append(line)
    return "".join(kept)


def extract_relative_markdown_links(md_text: str) -> list[str]:
    stripped = strip_fenced_code_blocks(md_text)
    hrefs: list[str] = []
    for match in INLINE_CODE_OR_LINK_RE.finditer(stripped):
        if match.group(1) is None:
            continue
        href = match.group(2).strip()
        if not href or href.startswith(("#", "http://", "https://", "mailto:")):
            continue
        hrefs.append(href)
    return hrefs


def rewrite_markdown_href(href: str, source_path: str, repo_root: Path = REPO_ROOT) -> str:
    href = href.strip()
    if not href or href.startswith(("#", "http://", "https://", "mailto:")):
        return href

    path_part, _, frag = href.partition("#")
    if not path_part:
        return f"#{frag}"

    base_dir = posixpath.dirname(source_path)
    resolved = posixpath.normpath(posixpath.join(base_dir, path_part))
    if resolved.startswith("../") or resolved == "..":
        return href

    if resolved in SOURCE_TO_SLUG:
        target = f"{SITE_ORIGIN}/docs/{SOURCE_TO_SLUG[resolved]}.md"
        return f"{target}#{frag}" if frag else target

    is_dir = path_part.endswith("/") or (repo_root / resolved).is_dir()
    kind = "tree" if is_dir else "blob"
    url = f"{GITHUB_REPO}/{kind}/main/{resolved}"
    return f"{url}#{frag}" if frag else url


def rewrite_markdown_links(md_text: str, source_path: str, repo_root: Path = REPO_ROOT) -> str:
    """Rewrite relative Markdown links while preserving fenced blocks and inline code."""
    out: list[str] = []
    fence_char = ""
    fence_len = 0

    def repl(match: re.Match[str]) -> str:
        if match.group(1) is None:
            return match.group(0)
        label = match.group(1)
        href = match.group(2)
        rewritten = rewrite_markdown_href(href, source_path, repo_root=repo_root)
        return f"[{label}]({rewritten})"

    for line in md_text.splitlines(keepends=True):
        if fence_len:
            out.append(line)
            if re.match(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$", line):
                fence_char = ""
                fence_len = 0
            continue

        m = FENCE_OPEN_RE.match(line)
        if m:
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            out.append(line)
            continue

        out.append(INLINE_CODE_OR_LINK_RE.sub(repl, line))

    return "".join(out)


class _HrefCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name == "href" and value is not None:
                self.hrefs.append(value)


def collect_local_hrefs(html_text: str) -> list[str]:
    parser = _HrefCollector()
    parser.feed(html_text)
    parser.close()
    return [h for h in parser.hrefs if h.startswith("/") and not h.startswith("//")]


def verify_dist_no_placeholders(dist_dir: Path) -> None:
    leftovers: list[str] = []
    for path in sorted(dist_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEMPLATE_TEXT_SUFFIXES:
            continue
        found = sorted(set(UNEXPANDED_PLACEHOLDER_RE.findall(path.read_text(encoding="utf-8"))))
        if found:
            leftovers.append(f"{path.relative_to(dist_dir)}: {', '.join(found)}")
    if leftovers:
        raise RuntimeError("Unexpanded version placeholders in site/dist:\n" + "\n".join(leftovers))


def verify_site(
    static_dir: Path,
    dist_dir: Path,
    version: str,
    minor_version: str,
    repo_root: Path = REPO_ROOT,
) -> None:
    errors: list[str] = []

    # Static template hardcoded-version guard
    for path in sorted(static_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEMPLATE_TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(static_dir)
        for hit in HARDCODED_IMAGE_TAG_RE.findall(text):
            errors.append(f"site/static/{rel}: hardcoded image tag {hit!r} (use {VERSION_PLACEHOLDER})")
        for hit in HARDCODED_BRAND_VER_RE.findall(text):
            errors.append(f"site/static/{rel}: hardcoded brand-ver {hit!r} (use {MINOR_VERSION_PLACEHOLDER})")

    # Guard 1: No orphan docs/*.md
    disk_docs = sorted(p.name for p in (repo_root / "docs").glob("*.md"))
    declared_docs = sorted(Path(p.source).name for p in DOC_PAGES)
    if disk_docs != declared_docs:
        errors.append(
            f"docs/*.md does not match DOC_PAGES: on disk={disk_docs!r}, declared={declared_docs!r}"
        )

    for page in DOC_PAGES:
        src_file = repo_root / page.source
        if not src_file.exists():
            errors.append(f"{page.source}: missing doc source")
            continue
        text = src_file.read_text(encoding="utf-8")
        for hit in HARDCODED_IMAGE_TAG_RE.findall(text):
            errors.append(f"{page.source}: hardcoded image tag {hit!r} (use :latest or <version> in docs)")
        for hit in HARDCODED_BRAND_VER_RE.findall(text):
            errors.append(f"{page.source}: hardcoded brand-ver {hit!r} (do not hardcode version strings in docs)")

    # Guard 2: Exact per-file version & placeholder parity
    expected_image = f"ghcr.io/scalefold/seekwright:{version}"
    expected_brand = f'<span class="brand-ver">{minor_version}</span>'
    expected_release = f"v{version}"

    for rel_path, expected in (
        ("index.html", expected_brand),
        ("app.js", expected_image),
        ("agents/index.html", expected_brand),
        ("agents/index.html", expected_image),
        ("search/index.html", expected_brand),
        ("fetch/index.html", expected_brand),
        ("docs/index.html", expected_brand),
        *((f"docs/{page.slug}/index.html", expected_brand) for page in DOC_PAGES),
        ("llms.txt", expected_image),
        ("llms.txt", expected_release),
        ("llms-full.txt", expected_image),
        ("llms-full.txt", expected_release),
    ):
        target = dist_dir / rel_path
        if not target.exists():
            errors.append(f"site/dist/{rel_path}: missing built file")
            continue
        if expected not in target.read_text(encoding="utf-8"):
            errors.append(f"site/dist/{rel_path}: missing expected {expected!r}")

    for path in sorted(dist_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in TEMPLATE_TEXT_SUFFIXES:
            continue
        found = sorted(set(UNEXPANDED_PLACEHOLDER_RE.findall(path.read_text(encoding="utf-8"))))
        if found:
            errors.append(f"site/dist/{path.relative_to(dist_dir)}: unexpanded placeholders {', '.join(found)}")

    # Guard 3: Agent artifact & discovery completeness
    required_artifacts = [
        "llms.txt",
        "llms-full.txt",
        "agents/index.html",
        *(f"docs/{page.slug}.md" for page in DOC_PAGES),
        *PUBLISHED_SKILLS,
    ]
    for rel_path in required_artifacts:
        artifact = dist_dir / rel_path
        if not artifact.is_file() or artifact.stat().st_size == 0:
            errors.append(f"site/dist/{rel_path}: missing or empty required agent artifact")

    sitemap_path = dist_dir / "sitemap.xml"
    sitemap_text = sitemap_path.read_text(encoding="utf-8") if sitemap_path.is_file() else ""
    for required_url in (
        f"{SITE_ORIGIN}/agents/",
        *(f"{SITE_ORIGIN}/docs/{page.slug}/" for page in DOC_PAGES),
    ):
        if f"<loc>{required_url}</loc>" not in sitemap_text:
            errors.append(f"site/dist/sitemap.xml: missing required URL {required_url!r}")

    search_index_path = dist_dir / "search-index.json"
    search_index_text = search_index_path.read_text(encoding="utf-8") if search_index_path.is_file() else "[]"
    search_entries = json.loads(search_index_text)
    if not any(entry.get("url") == "/agents/" for entry in search_entries):
        errors.append("site/dist/search-index.json: missing '/agents/' entry")

    llms_path = dist_dir / "llms.txt"
    llms_text = llms_path.read_text(encoding="utf-8") if llms_path.is_file() else ""

    # Guard 4: Redirect hygiene
    redirect_html_paths: set[Path] = set()
    redirect_routes: set[str] = set()
    for rpage in REDIRECT_PAGES:
        r_html = dist_dir / "docs" / rpage.slug / "index.html"
        redirect_html_paths.add(r_html.resolve())
        redirect_routes.add(f"/docs/{rpage.slug}")

        if not r_html.is_file():
            errors.append(f"site/dist/docs/{rpage.slug}/index.html: missing redirect stub")
        else:
            r_text = r_html.read_text(encoding="utf-8")
            if "noindex" not in r_text:
                errors.append(f"site/dist/docs/{rpage.slug}/index.html: missing noindex directive")

        if f"/docs/{rpage.slug}/" in sitemap_text or f"<loc>{SITE_ORIGIN}/docs/{rpage.slug}</loc>" in sitemap_text:
            errors.append(f"site/dist/sitemap.xml: must not include redirect route /docs/{rpage.slug}/")

        if any(entry.get("url", "").rstrip("/") == f"/docs/{rpage.slug}" for entry in search_entries):
            errors.append(f"site/dist/search-index.json: must not include redirect route /docs/{rpage.slug}/")

        if f"/docs/{rpage.slug}/" in llms_text or f"/docs/{rpage.slug}.md" in llms_text:
            errors.append(f"site/dist/llms.txt: must not include redirect route /docs/{rpage.slug}")

    # Guard 5a: Internal link integrity & redirect-link prohibition across non-redirect HTML
    for html_file in sorted(dist_dir.rglob("*.html")):
        if html_file.resolve() in redirect_html_paths:
            continue
        rel_html = html_file.relative_to(dist_dir)
        for href in collect_local_hrefs(html_file.read_text(encoding="utf-8")):
            path_only = href.split("#", 1)[0].split("?", 1)[0]
            norm = path_only.rstrip("/") or "/"
            if norm in redirect_routes:
                errors.append(f"site/dist/{rel_html}: forbidden link to redirect route {href!r}")
                continue
            if path_only == "/":
                target_ok = (dist_dir / "index.html").is_file()
            else:
                rel_target = path_only.lstrip("/")
                target_ok = (dist_dir / rel_target).is_file() or (dist_dir / rel_target / "index.html").is_file()
            if not target_ok:
                errors.append(f"site/dist/{rel_html}: broken internal link {href!r}")

    # Guard 5b: Relative Markdown link integrity in docs/*.md and skills/*/SKILL.md
    md_sources = sorted((repo_root / "docs").glob("*.md")) + sorted((repo_root / "skills").glob("*/SKILL.md"))
    for md_file in md_sources:
        rel_source = md_file.relative_to(repo_root).as_posix()
        base_dir = posixpath.dirname(rel_source)
        for href in extract_relative_markdown_links(md_file.read_text(encoding="utf-8")):
            path_part = href.split("#", 1)[0].split("?", 1)[0]
            if not path_part:
                continue
            if path_part.startswith("/"):
                errors.append(f"{rel_source}: non-repo-relative link {href!r}")
                continue
            resolved = posixpath.normpath(posixpath.join(base_dir, path_part))
            if resolved.startswith("../") or resolved == "..":
                errors.append(f"{rel_source}: relative link {href!r} escapes repository root")
                continue
            if not (repo_root / resolved).exists():
                errors.append(f"{rel_source}: broken relative Markdown link {href!r} (resolved to {resolved})")

    # Guard 5c: Audience boundary guard over DOC_PAGES sources and search-index.json
    for page in DOC_PAGES:
        src_file = repo_root / page.source
        if not src_file.is_file():
            continue
        src_text = src_file.read_text(encoding="utf-8")
        for token in FORBIDDEN_ENGINEERING_TOKENS:
            if token in src_text:
                errors.append(f"{page.source}: forbidden engineering token {token!r}")

    for token in FORBIDDEN_ENGINEERING_TOKENS:
        if token in search_index_text:
            errors.append(f"site/dist/search-index.json: forbidden engineering token {token!r}")

    if errors:
        raise RuntimeError("Site verification failed:\n" + "\n".join(errors))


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


def rewrite_link(href: str, source_path: str, repo_root: Path = REPO_ROOT) -> str:
    href = href.strip()
    if not href or href.startswith(("#", "http://", "https://", "mailto:")):
        return href

    path_part, _, frag = href.partition("#")
    if not path_part:
        return f"#{frag}"

    base_dir = posixpath.dirname(source_path)
    resolved = posixpath.normpath(posixpath.join(base_dir, path_part))
    if resolved.startswith("../") or resolved == "..":
        return href

    if resolved in SOURCE_TO_SLUG:
        target = f"/docs/{SOURCE_TO_SLUG[resolved]}/"
        return f"{target}#{frag}" if frag else target

    # Link to repository file or directory on GitHub
    is_dir = path_part.endswith("/") or (repo_root / resolved).is_dir()
    kind = "tree" if is_dir else "blob"
    url = f"{GITHUB_REPO}/{kind}/main/{resolved}"
    return f"{url}#{frag}" if frag else url


def render_inline(text: str, source_path: str, repo_root: Path = REPO_ROOT) -> str:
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
        url = rewrite_link(href, source_path, repo_root=repo_root)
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


def render_markdown(
    md_text: str, source_path: str, repo_root: Path = REPO_ROOT
) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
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
            rendered = render_inline(raw_title, source_path, repo_root=repo_root)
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
            th_html = "".join(f"<th>{render_inline(c, source_path, repo_root=repo_root)}</th>" for c in headers)
            tr_html = []
            for row in rows:
                padded = row + [""] * max(0, len(headers) - len(row))
                tds = "".join(
                    f"<td>{render_inline(c, source_path, repo_root=repo_root)}</td>"
                    for c in padded[: len(headers)]
                )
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
            out.append(f"<blockquote><p>{render_inline(bq_text, source_path, repo_root=repo_root)}</p></blockquote>")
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
                li_html.append(f"<li>{render_inline(item, source_path, repo_root=repo_root)}</li>")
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
        out.append(f"<p>{render_inline(para_text, source_path, repo_root=repo_root)}</p>")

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
    minor_version: str,
) -> str:
    sidebar_html = build_sidebar(active_slug)
    if active_slug is not None and source_path is not None:
        alternate_link = f'<link rel="alternate" type="text/markdown" href="/docs/{active_slug}.md" />'
        meta_links = (
            f'<a class="doc-raw-link" href="/docs/{active_slug}.md">Raw .md</a>'
            '<span class="doc-meta-sep" aria-hidden="true">·</span>'
            f'<a href="{GITHUB_REPO}/blob/main/{source_path}" target="_blank" rel="noreferrer">{source_path} ↗</a>'
        )
    else:
        alternate_link = '<link rel="alternate" type="text/plain" href="/llms.txt" title="LLMs index" />'
        meta_links = (
            '<a class="doc-raw-link" href="/llms.txt">llms.txt</a>'
            '<span class="doc-meta-sep" aria-hidden="true">·</span>'
            f'<a href="{GITHUB_REPO}" target="_blank" rel="noreferrer">github.com/scalefold/seekwright ↗</a>'
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)} | seekwright docs</title>
  <meta name="description" content="{html.escape(description)}" />
  {alternate_link}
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
        <span class="brand-ver">{html.escape(minor_version)}</span>
      </a>

      <nav class="nav" aria-label="Primary">
        <a href="/search/">Search</a>
        <a href="/fetch/">Fetch</a>
        <a class="nav-active" href="/docs/">Docs</a>
        <a href="/agents/">For Agents</a>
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
        <span class="doc-meta-links">{meta_links}</span>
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
        <a href="/agents/">For Agents</a>
        <a href="/llms.txt">llms.txt</a>
        <a href="{GITHUB_REPO}/blob/main/CONTRIBUTING.md" target="_blank" rel="noreferrer">Contributing</a>
        <a href="{GITHUB_REPO}" target="_blank" rel="noreferrer">GitHub ↗</a>
      </div>
    </div>
  </footer>

  <script src="/docs.js"></script>
</body>
</html>
"""


def render_redirect_page(page: RedirectPage) -> str:
    url = html.escape(page.target_url, quote=True)
    title = html.escape(page.title)
    github_path = html.escape(page.github_path)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex" />
  <meta http-equiv="refresh" content="0; url={url}" />
  <link rel="canonical" href="{url}" />
  <title>{title} | seekwright</title>
</head>
<body>
  <p>This contributor document moved to GitHub: <a href="{url}">{github_path}</a>.</p>
</body>
</html>
"""


def build_docs_home(minor_version: str) -> str:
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
        "<p><code>seekwright</code> is a local MCP and HTTP web search gateway exposing three tools: "
        "<code>search</code> across 18 providers, direct SSRF-checked <code>fetch</code>, and opt-in grounded <code>answer</code>. "
        "Every page below is built directly from the repository Markdown docs. "
        'Need raw Markdown or agent skills instead? Visit <a href="/agents/">For Agents</a> or fetch <a href="/llms.txt">llms.txt</a>.</p>'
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
        minor_version=minor_version,
    )


def build_llms_txt(version: str) -> str:
    doc_lines = [
        f"- [{page.title}]({SITE_ORIGIN}/docs/{page.slug}.md): {page.summary}"
        for page in DOC_PAGES
    ]
    return "\n".join(
        [
            "# seekwright",
            "",
            "> Local web search and public URL fetch gateway for agents over MCP, HTTP, and CLI. Starts free with keyless defaults and blocks paid providers unless you opt in.",
            "",
            f"Current release: v{version}",
            "",
            "## Quick Reference",
            "",
            "- MCP tools: `search`, `fetch`, `answer`",
            "- REST endpoints: `POST /api/v1/search`, `POST /api/v1/fetch`, `POST /api/v1/answer`, `GET /healthz`",
            "- Keyless defaults: `exa:free`, `parallel:free`, `freeserp`",
            "- Auth: `SEEKWRIGHT_API_KEY` (`Authorization: Bearer`) or `--no-auth`",
            f"- Container image: `ghcr.io/scalefold/seekwright:{version}`",
            "",
            "## Agent Skills",
            "",
            f"- [seekwright skill]({SITE_ORIGIN}/skills/seekwright/SKILL.md): Call a running seekwright HTTP server for search, fetch, and answer.",
            f"- [seekwright CLI script]({SITE_ORIGIN}/skills/seekwright/scripts/seekwright.py): Stdlib-only Python 3 CLI used by the seekwright skill.",
            f"- [seekwright-deploy skill]({SITE_ORIGIN}/skills/seekwright-deploy/SKILL.md): Install, configure, verify, and troubleshoot a seekwright deployment.",
            "",
            "## Documentation (Raw Markdown)",
            "",
            *doc_lines,
            "",
            "## Full Single-Fetch Bundle",
            "",
            f"- [llms-full.txt]({SITE_ORIGIN}/llms-full.txt): Single Markdown document containing this index, both agent skills, and all 8 documentation pages.",
            "",
            "## Contributing & Internals",
            "",
            f"- [AGENTS.md]({GITHUB_REPO}/blob/main/AGENTS.md): Contributor guidance, invariants, and links to engineering docs in the repository.",
            "",
        ]
    )


def build_llms_full_txt(
    llms_txt: str,
    rewritten_docs: dict[str, str],
    repo_root: Path = REPO_ROOT,
) -> str:
    parts: list[str] = [llms_txt.rstrip()]
    for skill_rel in ("skills/seekwright/SKILL.md", "skills/seekwright-deploy/SKILL.md"):
        skill_text = (repo_root / skill_rel).read_text(encoding="utf-8").strip()
        parts.append(f"\n---\n\n<!-- source: {skill_rel} -->\n\n{skill_text}")
    for page in DOC_PAGES:
        doc_text = rewritten_docs[page.slug].strip()
        parts.append(f"\n---\n\n<!-- source: {page.source} -->\n\n{doc_text}")
    return "\n".join(parts) + "\n"


def build_site(
    *,
    repo_root: Path = REPO_ROOT,
    site_root: Path | None = None,
    dist_dir: Path | None = None,
    check: bool = False,
) -> tuple[str, str]:
    effective_site_root = site_root if site_root is not None else repo_root / "site"
    static_dir = effective_site_root / "static"
    effective_dist_dir = dist_dir if dist_dir is not None else effective_site_root / "dist"

    version, minor_version = load_version(repo_root)
    replacements = {
        VERSION_PLACEHOLDER: version,
        MINOR_VERSION_PLACEHOLDER: minor_version,
    }

    if effective_dist_dir.exists():
        shutil.rmtree(effective_dist_dir)
    effective_dist_dir.mkdir(parents=True, exist_ok=True)

    # Copy static files (landing page, assets, and clean-URL editorial pages)
    editorial_pages = {"search.html": "search", "fetch.html": "fetch", "agents.html": "agents"}
    for item in static_dir.iterdir():
        if item.name in editorial_pages:
            slug = editorial_pages[item.name]
            out_dir = effective_dist_dir / slug
            out_dir.mkdir(parents=True, exist_ok=True)
            copy_static_file(item, out_dir / "index.html", replacements)
            continue
        dest = effective_dist_dir / item.name
        if item.is_dir():
            copy_static_tree(item, dest, replacements)
        else:
            copy_static_file(item, dest, replacements)

    # GitHub Pages markers
    shutil.copy2(effective_site_root / "CNAME", effective_dist_dir / "CNAME")
    (effective_dist_dir / ".nojekyll").write_text("", encoding="utf-8")

    # Docs home
    docs_dir = effective_dist_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "index.html").write_text(build_docs_home(minor_version), encoding="utf-8")

    # Render each canonical doc page, raw Markdown copy, and search index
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
            "text": "fetch tool SSRF public web structure path query offset HTML JSON JSONL CSV TSV Markdown PDF",
        },
        {
            "title": "For Agents",
            "section": "Agents",
            "url": "/agents/",
            "anchor": "",
            "snippet": "Machine-readable llms.txt, llms-full.txt, raw Markdown docs, seekwright skills, and setup prompt.",
            "text": "for agents llms.txt llms-full.txt raw Markdown seekwright skill seekwright-deploy skill setup prompt handoff",
        },
    ]

    rewritten_docs: dict[str, str] = {}

    for idx, page in enumerate(DOC_PAGES):
        src_file = repo_root / page.source
        if not src_file.exists():
            raise FileNotFoundError(f"Missing doc source: {src_file}")

        md_text = src_file.read_text(encoding="utf-8")
        body_html, toc, sections = render_markdown(md_text, page.source, repo_root=repo_root)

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
            minor_version=minor_version,
        )
        (page_dir / "index.html").write_text(page_html, encoding="utf-8")

        rewritten_md = rewrite_markdown_links(md_text, page.source, repo_root=repo_root)
        rewritten_docs[page.slug] = rewritten_md
        (docs_dir / f"{page.slug}.md").write_text(rewritten_md, encoding="utf-8")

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

    # Render noindex redirect stubs for de-listed engineering docs
    for rpage in REDIRECT_PAGES:
        r_dir = docs_dir / rpage.slug
        r_dir.mkdir(parents=True, exist_ok=True)
        (r_dir / "index.html").write_text(render_redirect_page(rpage), encoding="utf-8")

    # Publish agent skills
    for skill_rel in PUBLISHED_SKILLS:
        src_skill = repo_root / skill_rel
        if not src_skill.is_file():
            raise FileNotFoundError(f"Missing skill artifact: {src_skill}")
        dest_skill = effective_dist_dir / skill_rel
        dest_skill.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_skill, dest_skill)

    # Generate llms.txt and llms-full.txt
    llms_txt = build_llms_txt(version)
    (effective_dist_dir / "llms.txt").write_text(llms_txt, encoding="utf-8")
    llms_full_txt = build_llms_full_txt(llms_txt, rewritten_docs, repo_root=repo_root)
    (effective_dist_dir / "llms-full.txt").write_text(llms_full_txt, encoding="utf-8")

    (effective_dist_dir / "search-index.json").write_text(
        json.dumps(search_index, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    sitemap_urls = [
        f"{SITE_ORIGIN}/",
        f"{SITE_ORIGIN}/search/",
        f"{SITE_ORIGIN}/fetch/",
        f"{SITE_ORIGIN}/agents/",
        f"{SITE_ORIGIN}/docs/",
        *(f"{SITE_ORIGIN}/docs/{page.slug}/" for page in DOC_PAGES),
    ]
    sitemap_entries = "\n".join(f"  <url><loc>{url}</loc></url>" for url in sitemap_urls)
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{sitemap_entries}\n"
        "</urlset>\n"
    )
    (effective_dist_dir / "sitemap.xml").write_text(sitemap_xml, encoding="utf-8")

    verify_dist_no_placeholders(effective_dist_dir)
    if check:
        verify_site(static_dir, effective_dist_dir, version, minor_version, repo_root=repo_root)

    print(
        f"Built seekwright.dev v{version} into {effective_dist_dir} "
        f"({len(DOC_PAGES)} doc pages, {len(REDIRECT_PAGES)} redirects, "
        f"{len(search_index)} search entries, {len(sitemap_urls)} sitemap URLs)"
    )
    return version, minor_version


def main() -> None:
    parser = argparse.ArgumentParser(description="Build seekwright.dev static site and docs.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify version parity, agent artifacts, redirects, links, and audience boundaries.",
    )
    args = parser.parse_args()
    build_site(check=args.check)


if __name__ == "__main__":
    main()
