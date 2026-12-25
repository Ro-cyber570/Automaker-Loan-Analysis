# FilingSignal v2.0.0 Release Notes

## Highlights

FilingSignal v2.0.0 introduces an open-source, self-hosted Docker Compose stack so anyone can run the full financial credit monitor, PostgreSQL database, and Dagster investigation worker locally in three commands—with zero external API keys or cloud accounts required.

```bash
git clone https://github.com/Ro-cyber570/Automaker-Loan-Analysis.git
cd Automaker-Loan-Analysis
docker compose up -d --build
```

## What's New

- **Self-Hosted Docker Compose Stack (`docker-compose.yml`)**:
  - `postgres` (`postgres:16-alpine`) with internal-only networking and persistent `pgdata` volume.
  - `db-init` one-shot initializer (`scripts/init_self_hosted_db.py`) that idempotently applies schemas, views, and exception-workflow migrations, and seeds 300 sanitized public SEC rows (`sec-snapshot.json`) plus 4 sample Investigation Center items.
  - `web` (`credit-monitor-web/Dockerfile`): multi-stage production Next.js standalone image bound to `127.0.0.1:3000` with `/api/health`.
  - `worker` (`Dockerfile`): Python polling worker with container-unique `worker_id` (`hostname + pid`), PostgreSQL lease/heartbeat recovery, and shared rate-limit coordination.
- **Zero-Credential Demo Mode**:
  - `GROQ_API_KEY` and live SEC EDGAR ingestion (`FILINGSIGNAL_LIVE_SEC=0`) are optional; unresolved investigations cleanly record `ai_disabled_demo` / `groq_disabled_demo_mode` without failing.
  - Localhost-only demo admin (`FILINGSIGNAL_DEMO_MODE=1`) is guarded against accidental activation in Vercel/remote production environments.
- **Container Registry Workflow (`.github/workflows/docker-release.yml`)**:
  - Publishes version-tagged `filingsignal-web` and `filingsignal-worker` images to GitHub Container Registry (`ghcr.io`) on `v*` tags.

## Upgrade & Compatibility Notes

- Existing production Neon, Vercel, and GitHub Actions workflows are unchanged.
- `output: "standalone"` in `credit-monitor-web/next.config.ts` is enabled only when `NEXT_OUTPUT=standalone` is set (during Docker builds).
- Stopping containers with `docker compose down` preserves `pgdata`; `docker compose down -v` deletes all database state.
