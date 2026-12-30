# Data, storage, and backups

By default, `seekwright` writes **nothing** to disk. Optional disk writers stay
off unless you configure a path for them; everything else stays in memory.

## What is on disk, and when

| Writer | Enabled by | What lands on disk | Mode |
| --- | --- | --- | --- |
| Usage journal | `[dashboard] history_path` | One append-only JSONL file with one line per executed call | `0644` |
| Fetch page cache | `[fetch] cache_dir` | Extracted pages under one directory, each with a small JSON metadata record | Directory created (`0700`) |
| Extractor corpus | `[fetch] capture_dir` | One JSON record per local reader extraction (no automatic eviction) | Directory created |
| Nothing else | None | No PID file, no database, no session store, no migrations | None |

`GET /healthz` reads none of these files. Dashboard metrics backfill once from
the usage journal at startup and answer from memory after that, so the journal
file is never read on the serving path.

The usage journal is created with mode `0644` and is opened, appended to, and
closed per record. Concurrent readers never see partial lines, and no
long-lived file handle stays open.

There is **no search cache**: every `search` reaches a provider.
`[fetch] cache_dir` is a page cache only, stays off by default, and is bounded
by `cache_ttl_seconds` (default 300), `cache_max_entry_bytes` (default
33554432), and `cache_max_bytes` (default 268435456). It stores *extracted
text* rather than raw upstream response bodies.

`[fetch] capture_dir` is off by default. When set, it writes one JSON record
per read served by the local reader, including the URL, media type, status,
extraction backend name, full extraction result, and raw bytes handed to the
extractor. Unlike the page cache, the capture corpus has no automatic eviction
and keeps every record it writes for offline extractor evaluation. It records
only local extractions, skipping keyed fallback answers and page-cache hits. A
record larger than `capture_max_bytes` is dropped rather than truncated and
logged as a `capture.dropped` event naming the page. Because the corpus stores
every fetched URL and its page content, protect and rotate it with the same
care as the page cache.

## What the journal contains

The usage journal is content-free by design. It records 37 fields across three
line types (10 on a `search` line, 9 on a `fetch` line, and 18 on an `answer`
line) covering timings, provider, run ID, result counts, cost, and error class.
It never writes query text, URLs, or page content.

A line is appended only for calls the server **executed**, including provider
failures. Calls rejected before dispatch (such as an HTTP 400 naming an
unconfigured provider) leave the journal untouched. The journal file is created
at startup to verify that the target mount is writable; see
[`container.md`](container.md#mounts-and-what-happens-when-one-is-not-writable).

Query text and page content appear in logs only when you enable
`[logging] log_queries` or `[logging] log_content`. Even then, logs go strictly
to **stderr** and never to files opened by `seekwright`. Logs never emit
tracebacks or secrets.

When `[safety] enabled = true`, retrieved search metadata and fetched page text
are sent in bounded chunks to the operator-configured `[safety] endpoint` for
classification (the self-hosted `guard` container on internal Docker networks
when using `deploy/compose/compose.safety.yaml`). `[safety]` screens text
metadata only (titles, snippets, page text, source labels, and answers). It
never downloads or classifies image pixels and performs no visual or NSFW image
filtering; use `safe_search=true` and check the response `notice` to see whether
the chosen provider honored adult-content filtering. Model weights live on a
host directory mounted read-only into the `guard` container; neither
`seekwright` nor `guard` writes weights or request payloads to disk. Safety log
events (`safety.verdict` and `safety.error`), tool notices, and guard service
logs record only counts, scores, timings, and error classes; they never include
payload text, tokens, or credentials by default.

Image search results return image URLs and metadata rather than bytes. When
`deepseek` image search returns a DeepSeek CDN thumbnail or falls back to a
DeepSeek CDN image URL instead of an origin URL, those CDN URLs expire after 7
days (the fallback case also adds a response `notice`).

Text leaving the proxy inserts one zero-width space (`U+200B`) after the
opening delimiter of model special-token literals so a scraped page cannot
cause a downstream tokenizer to reject the response. The transformation is
reversible and idempotent.

## Backups and moves

Back up the usage journal with a standard file copy:

```bash
cp "$history_path" "$history_path.$(date -u +%Y%m%d).jsonl"   # or: tar czf
```

Nothing else needs to stay in sync with it: aggregates rebuild from the journal
at startup, so a file copy is a complete backup. At startup backfill, records
older than 370 days are trimmed automatically, keeping the file bounded without
a cron job.

In the container image, `/etc/seekwright` is mounted read-only for
configuration; `/var/lib/seekwright` needs a writable mount only when you
enable `[dashboard] history_path`, `[fetch] cache_dir`, or
`[fetch] capture_dir`. See
[`container.md`](container.md#mounts-and-what-happens-when-one-is-not-writable).

## Wiping

```bash
rm -f "$history_path"          # usage history
rm -rf "$cache_dir"            # page cache
rm -rf "$capture_dir"          # extractor corpus, if enabled
```

All three paths are safe to delete at any time. On the next start, `seekwright`
starts with an empty journal and an empty cache. No other state or credentials
exist on disk (keys come from the environment only), and searches are never
served from a cache.

## Metrics endpoints

The HTTP server exposes `GET /metrics` in Prometheus text exposition format
(`text/plain; version=0.0.4; charset=utf-8`), exporting bounded-cardinality
counters for requests (`tool`, `provider`, `status`), spend, duration, and
process uptime. Raw error text, queries, and URLs are never emitted as metric
labels.

With `[dashboard] enabled = true` (the default), the HTTP server also serves
`GET /dashboard/data` and `GET /dashboard/metrics` as JSON. All three routes
sit behind the same `Host`, `Origin`, and bearer-token guards as the rest of
the API, and they return HTTP 503 while the server is draining.

`--metrics` is a standalone CLI mode that prints the report and exits. It is
refused alongside `--check`, `--live`, `--http`, `--no-auth`, `--host`,
`--port`, or `--allowed-host`. `--json` formats that report as JSON and is
refused without `--metrics`. Both read the in-memory snapshot without opening
the journal file; the report's `journal` field shows whether the journal is off
or prints its configured path.
