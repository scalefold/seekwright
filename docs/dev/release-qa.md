# Release QA

Run this checklist before announcing a new release. It tests the published
artifacts and public docs from the perspective of a first-time user with no
configuration, keys, or registry login. [`testing.md`](testing.md) and
[`live-tests.md`](live-tests.md) cover the code and provider harness; this page
covers what users download and run.

## Lessons from earlier QA runs

- Check release assets and anonymous registry access first. Missing release
  tarballs and a private GHCR package both surface in seconds.
- Run the exact commands from `README.md` and `seekwright.dev`, including
  redirects and non-example URLs. Substituting `example.com` for everything
  hides redirect and docs/site drift bugs.
- Start with an empty `HOME` and no `SEEKWRIGHT_*` keys. That is the true
  zero-config, keyless path.
- Catalog documented install paths, flags, ports, and links before running
  commands. Parallel subagents can audit the repo and site while the binary
  checks run.
- Verify surprising output against source before filing a bug. For example,
  MCP `serverInfo.version` comes from `Version.mcp_server` and is separate
  from the release version.
- Skip source builds during release QA. Building `Containerfile` from source
  tests contributor setup instead of the published artifacts.
- Give parallel checks separate host ports (`8000`, `18000`, `18010`, or
  similar) and confirm no `seekwright` process remains after teardown.
- Run at least one live keyless search per keyless provider. `--check` can
  report a provider reachable while a live search fails.

## Environment

Run on a clean Linux `x86_64` host with Docker, Python 3, and `curl`. Start
with no `~/.config/seekwright` directory and no `docker login ghcr.io`.

## Phase A: Release artifacts and public registry

Confirm the GitHub Release is published rather than draft and inspect the
`.github/workflows/publish.yml` run for skipped or failed jobs. Both checks
below must pass before testing the binaries or images.

```bash
TAG="v0.2.2"   # replace with the release under test
VER="0.2.2"

# 1. Every advertised release asset returns HTTP 200.
for f in seekwright-linux-x86_64.tar.gz seekwright-macos-arm64.tar.gz SHA256SUMS; do
  code=$(curl -sIL -o /dev/null -w "%{http_code}" \
    "https://github.com/scalefold/seekwright/releases/download/${TAG}/${f}")
  echo "${code} ${f}"
done

# 2. Anonymous GHCR pull works without docker login.
docker pull "ghcr.io/scalefold/seekwright:${VER}"
docker pull "ghcr.io/scalefold/seekwright:latest"
```

## Phase B: Static binary, MCP stdio, HTTP, CLI, and Python skill

```bash
mkdir -p /tmp/sw-qa /tmp/sw-empty-home
cd /tmp/sw-qa
curl -fsSL "https://github.com/scalefold/seekwright/releases/download/${TAG}/seekwright-linux-x86_64.tar.gz" -o seekwright.tar.gz
curl -fsSL "https://github.com/scalefold/seekwright/releases/download/${TAG}/SHA256SUMS" -o SHA256SUMS
grep seekwright-linux-x86_64.tar.gz SHA256SUMS | sed 's/seekwright-linux-x86_64.tar.gz/seekwright.tar.gz/' | sha256sum -c -
tar -xzf seekwright.tar.gz
ldd ./seekwright 2>&1 | grep -q "not a dynamic executable" && echo "PASS: static binary"

# Diagnostics with no config and no keys.
HOME=/tmp/sw-empty-home ./seekwright --check
HOME=/tmp/sw-empty-home ./seekwright --metrics --json

# MCP stdio smoke: initialize, tools/list, keyless search, fetch.
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"qa","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search","arguments":{"query":"OCaml 5.3 released","max_results":2}}}' \
  '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"fetch","arguments":{"url":"https://example.com"}}}' \
  | HOME=/tmp/sw-empty-home ./seekwright | tr -d '\r'

# HTTP server, auth, built-in CLI examples, and SSRF.
HOME=/tmp/sw-empty-home SEEKWRIGHT_API_KEY="qa-token" ./seekwright --http &
SW_PID=$!
sleep 1

curl -fsS http://127.0.0.1:8000/healthz && echo
curl -s -o /dev/null -w "unauth /metrics (expect 401): %{http_code}\n" http://127.0.0.1:8000/metrics
curl -s -o /dev/null -w "auth /metrics (expect 200): %{http_code}\n" -H "Authorization: Bearer qa-token" http://127.0.0.1:8000/metrics

SEEKWRIGHT_API_KEY="qa-token" ./seekwright search "OCaml 5.3 released" --provider exa:free --max-results 2
SEEKWRIGHT_API_KEY="qa-token" ./seekwright search "OCaml 5.3 released" --provider parallel:free --max-results 2
SEEKWRIGHT_API_KEY="qa-token" ./seekwright search "OCaml 5.3 released" --provider freeserp --max-results 2
SEEKWRIGHT_API_KEY="qa-token" ./seekwright search "ocaml eio tutorial" --max-results 2 --json
SEEKWRIGHT_API_KEY="qa-token" ./seekwright fetch https://example.com --query "example"
SEEKWRIGHT_API_KEY="qa-token" ./seekwright fetch https://ocaml.org/docs --structure
SEEKWRIGHT_API_KEY="qa-token" ./seekwright fetch https://api.github.com/repos/scalefold/seekwright --path "license.spdx_id"
SEEKWRIGHT_API_KEY="qa-token" ./seekwright fetch http://127.0.0.1:8000/healthz || echo "PASS: SSRF blocked"

# Bundled Python skill CLI, run from a seekwright repo checkout.
SEEKWRIGHT_API_KEY="qa-token" python3 skills/seekwright/scripts/seekwright.py health
SEEKWRIGHT_API_KEY="qa-token" python3 skills/seekwright/scripts/seekwright.py search "OCaml 5.3" --max 2 --free
SEEKWRIGHT_API_KEY="qa-token" python3 skills/seekwright/scripts/seekwright.py fetch https://example.com --match "Example"

kill "$SW_PID" && wait "$SW_PID" 2>/dev/null || true
```

## Phase C: Hardened container and two-role Compose

```bash
# Hardened stdio container.
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"qa","version":"0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | docker run -i --rm --read-only --tmpfs /tmp --cap-drop=ALL --security-opt=no-new-privileges:true \
    "ghcr.io/scalefold/seekwright:${VER}" | tr -d '\r'

# Two-role Compose.
cd deploy/compose
cp search.env.example search.env
SEEKWRIGHT_API_KEY="qa-compose" docker compose pull
SEEKWRIGHT_API_KEY="qa-compose" docker compose up -d
sleep 3
curl -fsS http://127.0.0.1:8000/healthz && echo
curl -fsS http://127.0.0.1:8001/healthz && echo
curl -s -o /dev/null -w "search->fetch (expect 404): %{http_code}\n" -X POST http://127.0.0.1:8000/api/v1/fetch \
  -H "Authorization: Bearer qa-compose" -H "content-type: application/json" -d '{"url":"https://example.com"}'
curl -s -o /dev/null -w "fetch->search (expect 400): %{http_code}\n" -X POST http://127.0.0.1:8001/api/v1/search \
  -H "Authorization: Bearer qa-compose" -H "content-type: application/json" -d '{"query":"test","provider":"exa:free"}'

# Optional dashboard UI.
SEEKWRIGHT_API_KEY="qa-compose" docker compose --profile ui up -d
sleep 3
curl -fsS http://127.0.0.1:8080/ > /dev/null
curl -fsS http://127.0.0.1:8080/api/data > /dev/null

SEEKWRIGHT_API_KEY="qa-compose" docker compose --profile ui down -v
rm -f search.env
```

## Phase D: Links and website drift

- Check that every internal and external URL in `README.md`,
  `seekwright.dev/`, `seekwright.dev/docs/`, `seekwright.dev/search/`,
  `seekwright.dev/fetch/`, and `seekwright.dev/agents/` returns HTTP `200`.
- Check that `seekwright.dev/sitemap.xml` returns `200`, lists `/agents/` and
  all 8 user/operator doc pages, and excludes the 5 redirect stubs.
- Check that `seekwright.dev/app.js` and `seekwright.dev/agents/` match the
  current release container tag, default port (`8000`), and auth flags.
- Check that the agent surface endpoints return HTTP `200`, are non-empty, and
  match the current release version:
  - `seekwright.dev/llms.txt` and `seekwright.dev/llms-full.txt`
  - All 8 raw Markdown docs (`seekwright.dev/docs/<slug>.md` for `vision`,
    `distribution`, `configuration`, `reference-config`, `deploying`,
    `container`, `egress`, and `privacy`)
  - Published skills: `seekwright.dev/skills/seekwright/SKILL.md`,
    `seekwright.dev/skills/seekwright/scripts/seekwright.py`, and
    `seekwright.dev/skills/seekwright-deploy/SKILL.md`
- Check that the 5 legacy contributor redirect stubs
  (`/docs/architecture/`, `/docs/capabilities/`, `/docs/release-qa/`,
  `/docs/testing/`, `/docs/live-tests/`) return HTTP `200` with
  `<meta name="robots" content="noindex" />` redirecting to GitHub, and do not
  appear in `sitemap.xml`, `search-index.json`, or `llms.txt`.

## Teardown and reporting

Stop background daemons, remove test containers and temporary `.env` files,
confirm `git status` is clean, and confirm the test ports are free.

Group findings by severity:

- **P0 (showstoppers):** first-attempt failures such as missing assets, a
  private registry, or crashing copy-paste commands.
- **P1 (friction):** wrong ports, missing environment prerequisites, broken
  flags, or misleading errors.
- **P2 (polish):** minor copy drift, stale labels, or non-blocking nits.

End with a Go/No-Go verdict tied to specific user segments, such as Linux and
Docker users versus macOS binary users.

## Prompt for an agent QA pass

> Run a first-time user QA pass on `https://github.com/scalefold/seekwright`
> and `https://seekwright.dev` as someone seeing the project for the first
> time, with no config, no API keys, and no `docker login`.
>
> 1. Use parallel subagents to catalog every documented install method,
>    release asset, and quickstart or smoke-test command across the repo and
>    `seekwright.dev` (including `app.js`), and check all links for 404s.
> 2. Verify all GitHub Release assets (`linux-x86_64`, `macos-arm64`,
>    `SHA256SUMS`) and anonymous `docker pull` from GHCR first.
> 3. Test the static binary (`--check`, `--metrics`, MCP stdio, `--http` auth,
>    every exact `search` and `fetch` example on `README.md` and
>    `seekwright.dev`, SSRF refusal, Python skill CLI), hardened Docker
>    container, two-role `deploy/compose`, and companion dashboard UI.
> 4. Skip building `Containerfile` or `opam` from source unless asked.
> 5. Produce a prioritized P0/P1/P2 report of launch blockers and doc polish,
>    with exact commands and outputs.
