# Public demonstration deployment

The public demonstration at https://memreda.xyz runs **synthetic data only**. It is
one host running `deploy/docker-compose.demo.yml`:

| Service | Image | Network |
|---|---|---|
| `postgres` | `postgres:16.15-bookworm` | internal only |
| `api` | `deploy/api.Dockerfile` (FastAPI, runs as uid 10001) | internal only |
| `web` | `deploy/web.Dockerfile` (Vite build served by Caddy) | publishes 80 and 443 |

Caddy obtains a Let's Encrypt certificate for `MEMREDA_DOMAIN`, sets security headers
(HSTS, CSP, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`), proxies `/api/*` and
`/healthz` to the API, and serves the single-page app for every other path.

On start the API container runs `alembic upgrade head` as the migrator role, then
`python -m memreda.admin seed-demo` (idempotent), then uvicorn as the runtime role.

## Judge access

- The API runs with `MEMREDA_ENV=prod` and `MEMREDA_DEV_AUTH_ENABLED=false`.
  Development tokens are rejected (401). Configuration refuses to start if development
  auth and demo access are both enabled.
- `POST /api/v1/demo-access/session` exchanges a shared password for a `Demo` token
  signed with a separate secret (`MEMREDA_DEMO_ACCESS_SECRET`). The token is pinned to
  the demonstration tenant, expires after 8 hours, and carries the roles `analyst` and
  `viewer` only. It never carries `approver` or `admin`.
- A token is issued only if the configured tenant is labelled `data_origin =
  demonstration`. A wrong password returns 401 `invalid_password`; more than 10
  failures in 10 minutes returns 429.
- `GET /api/v1/demo-access` and `POST /api/v1/demo-access/session` are the only
  unauthenticated routes besides health checks (see `.kiro/steering/security.md`).

Judges can upload CSV files into the demonstration tenant because they hold the
analyst role. Uploads are limited to 1 MiB on this host. Reset the data with the
teardown command below if needed.

## Setup on a fresh host

Requirements: Docker with Compose, `git`, `python3`, ports 80 and 443 open, and a DNS
A record for the domain pointing at the host.

```bash
git clone https://github.com/Laolex/memreda.git && cd memreda
deploy/init-demo-env.sh        # writes deploy/.env.demo (mode 600), prints the judge password once
export MEMREDA_DOMAIN=memreda.xyz
export MEMREDA_GIT_SHA=$(git rev-parse HEAD)
export MEMREDA_LOCK_SHA256=$(sha256sum backend/uv.lock | cut -d' ' -f1)
docker compose -f deploy/docker-compose.demo.yml up -d --build
```

`init-demo-env.sh` generates random database passwords, the demo password and the
demo token secret, and never overwrites an existing file. `deploy/.env.demo` is
gitignored. Store the judge password only in the submission's private credentials field.

## Checks after deployment

```bash
curl -s https://memreda.xyz/healthz
curl -s https://memreda.xyz/api/v1/demo-access                # {"enabled":true}
curl -s -o /dev/null -w '%{http_code}\n' https://memreda.xyz/api/v1/products   # 401
```

## Teardown

```bash
docker compose -f deploy/docker-compose.demo.yml down        # keep data
docker compose -f deploy/docker-compose.demo.yml down -v     # delete all data; the next start re-seeds
```
