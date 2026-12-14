# Data, storage, and backups

The default deployment writes **nothing** to disk. Optional writers are off
unless configured by path; everything else stays in memory.

## What is on disk, and when

| Writer | Turned on by | What lands there | Mode |
| --- | --- | --- | --- |
| Usage journal | `[dashboard] history_path` | one append-only JSONL file, one line per call this server executed | `0644` |
| Fetch page cache | `[fetch] cache_dir` | extracted pages under one directory, with a small JSON meta record each | created by `Page_cache` through the Eio filesystem |
| Extractor corpus | `[fetch] capture_dir` | one JSON record per local reader extraction (no eviction) | created by `Capture` through the Eio filesystem |
| Nothing else | — | no pid file, no state, no session store, no migrations | — |

`GET /healthz` reads none of it; the dashboard backfills once from the journal at
startup and then answers from memory, so the journal file is never read on the
serving path.

The journal's `0o644` mode is set at its append-open site in `lib/usage.ml`; the
file is opened, written, and closed per record, so a concurrent reader never sees
a partial line and no long-lived handle is held.

There is **no search cache**: every `search` reaches a provider. `[fetch] cache_dir`
is a page cache only, is off by default, and is bounded by three keys:
`cache_ttl_seconds` (default 300), `cache_max_entry_bytes` (default 33554432),
and `cache_max_bytes` (default 268435456). It caches *extracted text*, never the
upstream response body, so a cache directory is not a copy of what a vendor sent
you.

`[fetch] capture_dir` is off by default; when set it writes one JSON record per read the local
reader serves: the URL, media type, status, the extraction backend's name and full result, and
the bytes the extractor was given. Unlike the cache it keeps what it writes (there is no
eviction) — a corpus for evaluating the extractor — and records only the local reader's own
extractions, never a keyed fallback rung's answer and never a page the cache already held. A
record over `capture_max_bytes` is dropped rather than truncated, and the drop is reported as a
`capture.dropped` log line naming the page that was lost. The corpus names every URL it holds
and the page content beside it, so a corpus directory is as sensitive as the pages it holds and
wants the same treatment as the cache directory.

## What the journal contains

The journal is content-free by design: 37 fields across the three line kinds —
10 on a `search` line, 9 on a `fetch` line, 18 on an `answer` line — all timings,
provider, run id, result counts, cost and error class, and no query text, no URL
and no page content. `Usage` writes it and the dashboard reads it; both are the
same in-memory aggregates. The field list is pinned in
`tools/surface.expected` ("Usage-journal fields") and in `journal_fields` in
`lib/server.ml`, so a new field is a deliberate change to the manifest.

A line appears for a call this server **executed**, a provider failure included —
a call it refused before dispatch writes nothing, so a 400 from naming a provider
this build did not compile leaves the file untouched. The file itself is created at
startup, because `Usage.create` opens it to prove the mount is writable; see
[`container.md`](container.md#mounts-and-what-happens-when-one-is-not-writable).

Query text and page content appear in logs only under the two explicit logging
switches, `[logging] log_queries` and `[logging] log_content`, and even then they
go to **stderr**, never into a file this process opened. Logs never carry a
traceback and never carry a secret: the discipline is enforced by an AST guard
(`test/log_guard/`), not by review.

Text that leaves the proxy goes through `sanitize_text`, which inserts one U+200B
after the opening delimiter of every model special-token literal, so a scraped
page cannot make a calling tokenizer reject the whole response. It is reversible
and idempotent.

## Backups and moves

The journal is a file you can copy:

```bash
cp "$history_path" "$history_path.$(date -u +%Y%m%d).jsonl"   # or: tar czf
```

Nothing needs to be in sync with it: the aggregates rebuild from the file at
startup, so a copy is a complete backup. Retention is not a knob —
`Usage` trims to `keep_days` (370) when it backfills, so the file stays
small without a cron job.

In the container image, `/etc/seekwright` is mounted read-only for config;
`/var/lib/seekwright` only needs a writable mount if you enable
`[dashboard] history_path`, `[fetch] cache_dir`, or `[fetch] capture_dir`. See
[`container.md`](container.md#mounts-and-what-happens-when-one-is-not-writable).

## Wiping

```bash
rm -f "$history_path"          # usage history
rm -rf "$cache_dir"            # page cache
rm -rf "$capture_dir"          # extractor corpus, if enabled
```

All three are safe to remove at any time: the next start backfills from an empty
journal and starts with an empty cache. There is no other state to clear, no key
on disk (credentials come from the environment only), and no cache an attacker
could poison into a search answer — searches are never served from a cache.

## Metrics endpoints

The HTTP server serves `GET /metrics` in Prometheus text exposition format
(`text/plain; version=0.0.4; charset=utf-8`), exporting bounded-cardinality
counters for requests (`tool`, `provider`, `status`), spend, duration, and
process uptime. Raw error text, queries, and URLs are never emitted as labels.

With `[dashboard] enabled = true` (the default) the HTTP server also serves
`GET /dashboard/data` and `GET /dashboard/metrics` as JSON. All three routes sit
behind the same host, origin, and bearer auth guards as the rest of the API, and
they answer 503 while the server is draining.

`--metrics` is a separate mode, not a serving option: it prints the report and
exits, and is refused beside `--check`, `--live`, `--http`, `--host`, `--port` or
`--allowed-host`. `--json` narrows that report to machine-readable JSON and is
refused without `--metrics`. Both read the in-memory snapshot
(`Usage.snapshot`), so neither opens the journal file; the report's own
`journal` field says whether the journal is off or at what path.
