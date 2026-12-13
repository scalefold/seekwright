# Seekwright Companion Dashboard

Optional standalone web UI that reads a running `seekwright --http` instance's
`GET /dashboard/data` JSON endpoint. It is intentionally separate from the
`seekwright` binary and disabled by default in `deploy/compose/compose.yaml`.

## Security model

- `server.py` authenticates to Seekwright server-side using `SEEKWRIGHT_API_KEY`
  (`Authorization: Bearer <token>`), so the token never reaches the browser.
- The companion UI has **no authentication of its own**: any caller that can reach
  its port can view `/api/data` (request counts, spend, provider names, and recent
  timestamps). Keep `SEEKWRIGHT_PUBLISH` on `127.0.0.1` (the default) or place an
  authenticating reverse proxy in front of it.
- Every response sets strict `Content-Security-Policy`, `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`.
- `app.js` renders exclusively via `document.createElement` and `textContent`
  (zero `innerHTML`).

## Running locally

```bash
SEEKWRIGHT_URL=http://127.0.0.1:8000 \
SEEKWRIGHT_API_KEY="your-token" \
python3 deploy/dashboard/server.py
```

Or via Docker Compose opt-in profile (export `SEEKWRIGHT_API_KEY` in the shell or
`deploy/compose/.env` so `search` and `dashboard` share the same bearer token):

```bash
SEEKWRIGHT_API_KEY="your-token" \
docker compose -f deploy/compose/compose.yaml --profile ui up --build
```
