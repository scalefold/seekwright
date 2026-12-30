#!/usr/bin/env python3
"""Stdlib-only CLI for a running seekwright HTTP listener.

Environment:
  SEEKWRIGHT_URL            Base URL (default: http://127.0.0.1:8000)
  SEEKWRIGHT_FETCH_URL      Optional override for `fetch` in two-role deployments
  SEEKWRIGHT_API_KEY        Optional bearer token (sent as Authorization: Bearer)
  SEEKWRIGHT_FETCH_API_KEY  Optional bearer-token override for `fetch` in two-role deployments
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = "http://127.0.0.1:8000"
TIMEOUT_S = 120


def _base_url(cli_server: str | None, *, is_fetch: bool = False) -> str:
    if cli_server:
        url = cli_server
    elif is_fetch and os.environ.get("SEEKWRIGHT_FETCH_URL"):
        url = os.environ["SEEKWRIGHT_FETCH_URL"]
    else:
        url = os.environ.get("SEEKWRIGHT_URL") or DEFAULT_URL
    return url.rstrip("/")


def _request(
    base_url: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    auth: bool = True,
    is_fetch: bool = False,
) -> dict[str, Any]:
    url = f"{base_url}{path}"
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if auth:
        token = (
            os.environ.get("SEEKWRIGHT_FETCH_API_KEY", "").strip()
            if is_fetch and os.environ.get("SEEKWRIGHT_FETCH_API_KEY", "").strip()
            else os.environ.get("SEEKWRIGHT_API_KEY", "").strip()
        )
        if token:
            headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        msg = body.strip()
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                msg = parsed["error"]
        except json.JSONDecodeError:
            pass
        hint = ""
        if exc.code == 401:
            hint = " (set SEEKWRIGHT_API_KEY)"
        elif exc.code == 421:
            hint = " (server --allowed-host rejected the Host header)"
        print(f"seekwright: HTTP {exc.code}: {msg}{hint}", file=sys.stderr)
        raise SystemExit(1) from None
    except urllib.error.URLError as exc:
        print(f"seekwright: cannot reach {url}: {exc.reason}", file=sys.stderr)
        raise SystemExit(1) from None
    except json.JSONDecodeError as exc:
        print(f"seekwright: invalid JSON from {url}: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


def _print_search(data: dict[str, Any]) -> None:
    provider = data.get("provider", "?")
    results = data.get("results") or []
    print(f"provider: {provider} | results: {len(results)}")
    for idx, item in enumerate(results, start=1):
        title = item.get("title") or "(untitled)"
        url = item.get("url") or ""
        meta_parts = []
        if item.get("published_date"):
            meta_parts.append(str(item["published_date"]))
        if item.get("score") is not None:
            meta_parts.append(f"score={item['score']}")
        meta = f" ({' · '.join(meta_parts)})" if meta_parts else ""
        print(f"\n[{idx}] {title}{meta}")
        print(f"    {url}")
        if item.get("image_url"):
            print(f"    image: {item['image_url']}")
        if item.get("thumbnail_url"):
            print(f"    thumbnail: {item['thumbnail_url']}")
        info_parts = []
        width, height = item.get("width"), item.get("height")
        if (
            isinstance(width, int)
            and not isinstance(width, bool)
            and isinstance(height, int)
            and not isinstance(height, bool)
        ):
            info_parts.append(f"{width}x{height}")
        if item.get("source"):
            info_parts.append(str(item["source"]))
        if info_parts:
            print(f"    info: {' · '.join(info_parts)}")
        body = item.get("snippet") or item.get("text")
        if body:
            for line in str(body).strip().splitlines():
                print(f"    {line}")
    if data.get("notice"):
        print(f"\nnotice: {data['notice']}")


def _print_fetch(data: dict[str, Any]) -> None:
    print(f"url: {data.get('url', '')}")
    if data.get("title"):
        print(f"title: {data['title']}")
    if data.get("total_chars") is not None:
        trunc = " (truncated)" if data.get("truncated") else ""
        print(f"chars: {data['total_chars']}{trunc}")
    if data.get("text"):
        print()
        print(data["text"])
    if data.get("matches"):
        for m in data["matches"]:
            print(f"\n--- match at offset {m.get('offset', 0)} ---")
            print(m.get("text", ""))
    if data.get("notice"):
        print(f"\nnotice: {data['notice']}")


def _print_answer(data: dict[str, Any]) -> None:
    print(
        f"model: {data.get('model', '?')} | depth: {data.get('depth', '?')} "
        f"| searches: {data.get('searches', 0)} | fetched: {data.get('fetched', 0)}"
    )
    if data.get("truncated"):
        print("note: answer reached model output cap")
    print()
    print(data.get("answer", ""))
    sources = data.get("sources") or []
    if sources:
        print("\nsources:")
        for idx, src in enumerate(sources, start=1):
            print(f"  [{idx}] {src.get('title', '(untitled)')} ({src.get('provider', '?')})")
            print(f"      {src.get('url', '')}")
    if data.get("notice"):
        print(f"\nnotice: {data['notice']}")


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--server",
        default=argparse.SUPPRESS,
        help="Override SEEKWRIGHT_URL (e.g. http://127.0.0.1:8000)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print raw JSON response",
    )

    parser = argparse.ArgumentParser(
        prog="seekwright.py",
        description="CLI client for a running seekwright HTTP listener.",
    )
    parser.add_argument("--server", default=None, help="Override SEEKWRIGHT_URL (e.g. http://127.0.0.1:8000)")
    parser.add_argument("--json", action="store_true", default=False, help="Print raw JSON response")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", parents=[common], help="Probe GET /healthz")

    p_search = sub.add_parser("search", parents=[common], help="Run a web or image search")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--search-type", choices=["web", "image"], help="Search type: web (default) or image")
    p_search.add_argument("--max", dest="max_results", type=int, help="Max results (1-20)")
    p_search.add_argument("--free", action="store_true", help="Restrict to free providers (mode=free)")
    p_search.add_argument("--provider", help="Pin a specific provider")
    p_search.add_argument("--recency", choices=["day", "week", "month", "year"])
    p_search.add_argument("--lang", help="Two-letter language code (e.g. en)")
    p_search.add_argument("--include-domain", action="append", dest="include_domains")
    p_search.add_argument("--exclude-domain", action="append", dest="exclude_domains")
    p_search.add_argument("--safety", choices=["off", "warn", "quarantine", "block"])

    p_fetch = sub.add_parser("fetch", parents=[common], help="Fetch and extract readable text from a URL")
    p_fetch.add_argument("url", help="http(s) URL to fetch")
    p_fetch.add_argument("--match", "--query", dest="query", help="Return passages matching text")
    p_fetch.add_argument("--path", help="Select a JSON path or CSV slice")
    p_fetch.add_argument("--offset", type=int, help="Character offset for truncated pages")
    p_fetch.add_argument("--structure", action="store_true", help="Return document shape only")
    p_fetch.add_argument("--provider", help="Pin a specific fetch provider")
    p_fetch.add_argument("--safety", choices=["off", "warn", "quarantine", "block"])

    p_answer = sub.add_parser("answer", parents=[common], help="Get a cited answer (requires agent mode)")
    p_answer.add_argument("query", help="Question to answer")
    p_answer.add_argument("--depth", choices=["brief", "report"], default="brief")
    p_answer.add_argument("--provider", help="Pin a specific search provider")
    p_answer.add_argument("--extra-query", action="append", dest="extra_queries")
    p_answer.add_argument("--safety", choices=["off", "warn", "quarantine", "block"])

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.cmd == "health":
        targets = [("server", _base_url(args.server))]
        fetch_override = os.environ.get("SEEKWRIGHT_FETCH_URL", "").strip()
        if not args.server and fetch_override and fetch_override.rstrip("/") != targets[0][1]:
            targets.append(("fetch", fetch_override.rstrip("/")))
        results = [(label, _request(url, "/healthz", auth=False)) for label, url in targets]
        if args.json:
            out: Any = results[0][1] if len(results) == 1 else {k: v for k, v in results}
            print(json.dumps(out, indent=2))
        else:
            for label, data in results:
                prefix = f"[{label}] " if len(results) > 1 else ""
                providers = ", ".join(data.get("providers") or []) or "(none)"
                print(
                    f"{prefix}status: {data.get('status', '?')} | providers: {providers} "
                    f"| uptime_s: {data.get('uptime_s', '?')}"
                )
        return 0

    if args.cmd == "search":
        if args.free and args.provider:
            print("seekwright: --free and --provider cannot be combined", file=sys.stderr)
            return 2
        payload: dict[str, Any] = {"query": args.query}
        if args.search_type:
            payload["search_type"] = args.search_type
        if args.max_results is not None:
            payload["max_results"] = args.max_results
        if args.free:
            payload["mode"] = "free"
        if args.provider:
            payload["provider"] = args.provider
        if args.recency:
            payload["recency"] = args.recency
        if args.lang:
            payload["language"] = args.lang
        if args.include_domains:
            payload["include_domains"] = args.include_domains
        if args.exclude_domains:
            payload["exclude_domains"] = args.exclude_domains
        if args.safety:
            payload["safety"] = args.safety
        data = _request(_base_url(args.server), "/api/v1/search", payload)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            _print_search(data)
        return 0

    if args.cmd == "fetch":
        selectors = sum(
            [
                args.query is not None,
                args.path is not None,
                args.offset is not None,
                bool(args.structure),
            ]
        )
        if selectors > 1:
            print(
                "seekwright: pass at most one of --match, --path, --offset, or --structure",
                file=sys.stderr,
            )
            return 2
        payload = {"url": args.url}
        if args.query is not None:
            payload["query"] = args.query
        if args.path is not None:
            payload["path"] = args.path
        if args.offset is not None:
            payload["offset"] = args.offset
        if args.structure:
            payload["structure"] = True
        if args.provider:
            payload["provider"] = args.provider
        if args.safety:
            payload["safety"] = args.safety
        data = _request(_base_url(args.server, is_fetch=True), "/api/v1/fetch", payload, is_fetch=True)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            _print_fetch(data)
        return 0

    if args.cmd == "answer":
        payload = {"query": args.query, "depth": args.depth}
        if args.provider:
            payload["provider"] = args.provider
        if args.extra_queries:
            payload["extra_queries"] = args.extra_queries
        if args.safety:
            payload["safety"] = args.safety
        data = _request(_base_url(args.server), "/api/v1/answer", payload)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            _print_answer(data)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
