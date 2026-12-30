# seekwright

Self-hosted MCP server for web search and URL fetch. One static binary exposes
three tools (`search`, `fetch`, and `answer`) across 18 providers (including
keyless `exa:free`, `parallel:free`, `freeserp`, and self-hosted `searxng`)
behind one normalized interface. You can start with no API key or config file,
so coding agents, local models, and scripts share the same routing, provider
attribution, and free defaults without tying search to your LLM provider.

## Quick start

### Option A: Local MCP over stdio (recommended for personal use)

Stdio is the safest default for a local coding agent: no open port, no bearer
token to manage, in-process SSRF protection, and nothing written to disk.

**Native binary** (Linux `x86_64` static, macOS `arm64` from [GitHub Releases](https://github.com/scalefold/seekwright/releases)):

```json
{
  "mcpServers": {
    "seekwright": {
      "command": "seekwright"
    }
  }
}
```

**Or containerized stdio** (adds read-only rootfs and Linux capability drop):

```json
{
  "mcpServers": {
    "seekwright": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "--read-only",
        "--tmpfs", "/tmp",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "ghcr.io/scalefold/seekwright:latest"
      ]
    }
  }
}
```

With no config file, `seekwright` starts on the keyless providers (`exa:free`,
`parallel:free`, `freeserp`). Verify locally with `seekwright --check`.

### Option B: HTTP server (shared, remote, or behind a proxy/gateway)

```bash
docker run -d --name seekwright -p 127.0.0.1:8000:8000 \
  -e SEEKWRIGHT_API_KEY="change-me" \
  ghcr.io/scalefold/seekwright:latest --http --host 0.0.0.0

curl -s http://127.0.0.1:8000/healthz
```

(With the native binary: `SEEKWRIGHT_API_KEY="change-me" seekwright --http`.)

- Exposes streamable HTTP MCP at `/mcp` and REST at `POST /api/v1/{search,fetch,answer}`.
- Every route except `GET /healthz` requires `Authorization: Bearer <token>` by
  default (set `SEEKWRIGHT_API_KEY`, omit it for an ephemeral token printed once
  to stderr, or pass `--no-auth` behind a trusted proxy/gateway such as LiteLLM).
- When mixing paid provider keys with `fetch` on a shared host, split into the
  two-role Compose stack (`deploy/compose/`); see [`docs/deploying.md`](docs/deploying.md).

## The three tools

| Tool | What it does |
| --- | --- |
| `search` | One query to one provider, normalized results with provider attribution. `mode="free"` restricts to providers that cannot bill. `search_type="image"` runs image search across 7 image-capable providers (`deepseek`, `parallel`, `parallel:free`, `scrappa`, `searxng`, `serpapi`, and `serper`, including keyless `parallel:free` and self-hosted `searxng`). |
| `fetch` | Extracts readable text from a URL (HTML, plain text, JSON, CSV; PDFs are refused). Supports `query`, `path`, `offset`, and `structure=true`. With `[fetch] allow_images = true`, `fetch` also reads image bytes from an `image_url` returned by image search. |
| `answer` | Fixed retrieval plan, one model call, and citations validated against fetched pages. Disabled until `[agent] enabled = true`. |

## Add providers or keys

Config path: `$SEEKWRIGHT_CONFIG` or `~/.config/seekwright/config.toml`.
API keys come only from `SEEKWRIGHT_<BACKEND>_API_KEY` environment variables
(for example `SEEKWRIGHT_EXA_API_KEY` or `SEEKWRIGHT_SERPER_API_KEY`), never
from TOML.

```toml
default_provider = "exa:free"

[providers."exa:free"]
enabled = true

[providers.freeserp]
enabled = true
```

Full config reference, provider list, and exit codes: [`docs/configuration.md`](docs/configuration.md).

## CLI & agent skills

- **Local config & upstream check** (reads local config and probes upstreams directly; does not require a running `--http` server):
  ```bash
  seekwright --check
  ```
- **Built-in CLI** (talks to a running `--http` server using `SEEKWRIGHT_API_KEY` if set):
  ```bash
  seekwright search "OCaml 5.3 released" --provider exa:free
  seekwright search "golden gate bridge" --search-type image --provider parallel:free
  seekwright fetch https://example.com --query "status code"
  ```
- **Agent skills** (for shell-only agents or remote servers without MCP):
  [`skills/seekwright/`](skills/seekwright/SKILL.md) ships a zero-dependency
  Python CLI (`skills/seekwright/scripts/seekwright.py`), and
  [`skills/seekwright-deploy/`](skills/seekwright-deploy/SKILL.md) guides setup.
  Agents can also read the plain-text index at
  [`https://seekwright.dev/llms.txt`](https://seekwright.dev/llms.txt).

## What it will not do

- **No accounts or per-caller quotas:** one optional shared bearer token guards HTTP.
- **No search cache or query corpus:** every search reaches a provider; `fetch` cache/capture is opt-in and local.
- **No silent billable escalation or guessed routing:** callers pick a provider or inherit an explicit default.
- **No PDF text:** `fetch` returns an error on PDFs.
- **No in-process outbound proxy:** egress is enforced at the network boundary ([`docs/egress.md`](docs/egress.md)).

By default the process writes nothing to disk; see [`docs/privacy.md`](docs/privacy.md).

## Docs

### User & Operator Docs

Published at [`https://seekwright.dev/docs/`](https://seekwright.dev/docs/):

| Page | Covers |
| --- | --- |
| [`docs/deploying.md`](docs/deploying.md) | Stdio, single-container HTTP (proxy/gateway), and hardened two-role Compose |
| [`docs/configuration.md`](docs/configuration.md) | Config sections, env vars, flags, and exit codes |
| [`docs/reference-config.md`](docs/reference-config.md) | Complete annotated `config.toml` reference and secrets checklist |
| [`docs/container.md`](docs/container.md) | Container runtime contract, mounts, health checks, and upgrades |
| [`docs/distribution.md`](docs/distribution.md) | Pre-built binaries, container image, checksums, and install channels |
| [`docs/egress.md`](docs/egress.md) | Outbound provider endpoints, firewalls, and TLS trust store |
| [`docs/privacy.md`](docs/privacy.md) | Disk writes, logs, metrics, and wiping |
| [`docs/vision.md`](docs/vision.md) | Product scope, precedence, and non-goals |

### Contributing & Internals

- Building from source, architecture, capability grants, testing gates, and
  frozen surface manifests: [`CONTRIBUTING.md`](CONTRIBUTING.md),
  [`docs/dev/`](docs/dev/), [`lib/caps/README.md`](lib/caps/README.md), and
  [`tools/surface.expected`](tools/surface.expected).

Licensed under Apache-2.0 ([`LICENSE`](LICENSE)).
