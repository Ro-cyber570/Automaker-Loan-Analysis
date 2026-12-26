# FilingSignal Architecture

FilingSignal is an open-source, self-hosted and cloud-deployable SEC financial monitoring and verification platform covering **502 companies** (`500` S&P 500 constituents plus `2` pre-existing monitored issuers) across **2021–2026** (`11,320` quarterly observations).

## 1. Overall System Architecture & Data Flow

```mermaid
flowchart LR
  SEC["SEC EDGAR Archives & APIs\n(submissions, companyfacts, FilingSummary, _pre/_cal/_lab, XML)"] -->|Rate-limited <= 8.5 req/s| INGEST["Python Ingestion & Discovery\n(sp500_discovery.py, sp500_ingest.py, ingest_company.py)"]
  INGEST -->|Raw & Normalized 5Y History| PARQUET["Local Parquet + DuckDB\n(facts_raw & quarterly_metrics, zstd)"]
  INGEST -->|Curated Facts & Exceptions| PG["PostgreSQL / Neon\n(company_quarterly_facts, exceptions, resolutions)"]
  PG -->|Open Exceptions| WORKER["Statement-Aware & Dagster Workers\n(statement_xbrl.py, batch_investigate.py, dagster_investigation.py)"]
  WORKER -->|Unresolved Ambiguities Only| GROQ["Groq LLM (Optional)\n(SecFilingToolbox, qwen/qwen3.8-27b)"]
  GROQ -->|Grounded Proposals| VERIFY["Python Verification Gate\n(verify_proposal + audit_history)"]
  WORKER --> VERIFY
  VERIFY -->|Approved Overlays| PG
  PG -->|v_effective_company_quarterly_facts| API["Next.js App Router APIs\n(/api/companies, /api/financials, /api/investigations/*)"]
  API --> UI["Financial Research Terminal UI\n(Overview, Explorer, Quality, Investigations, Stress)"]
```

## 2. Technology Choices & Rationale

| Layer | Technology | Why Selected |
| --- | --- | --- |
| **Database** | PostgreSQL 16 (Neon cloud / Alpine local) | Transactional integrity (`FOR UPDATE` job leases), immutable `audit_history`, SQL views (`v_effective_company_quarterly_facts`), zero-cost Neon free tier (`103 MB` / `512 MB`). |
| **Analytical Archive** | DuckDB + Zstd Parquet | Columnar compression (`~50.3 MB` for `4.99M` raw facts, `~43.8 MB` for quarterly metrics) and fast ad-hoc SQL without a separate warehouse or Spark cluster. |
| **Extraction & Verification** | Python 3.12 (`xml.etree`, `Decimal`, `psycopg`) | Exact fixed-point arithmetic (`Decimal`), native SEC XBRL linkbase parsing (`_pre.xml`, `_cal.xml`, `_lab.xml`), and deterministic unit testability. |
| **Orchestration** | Dagster + GitHub Actions | Dagster provides typed op graphs and retry policies for single-job investigations; GitHub Actions provides zero-cost 6-hour SEC refresh and daily comment schedules. |
| **Targeted AI** | Groq (`qwen/qwen3.8-27b`, optional) | Free-tier inference for ambiguous footnote interpretation; strictly optional and never required for deterministic verification or self-hosted demo mode. |
| **Frontend** | Next.js 16 (App Router) + React + Recharts | Server-side bounded pagination (`/api/financials`), lightweight directory (`/api/companies`), and responsive dark terminal UI deployed on Vercel. |

## 3. SEC EDGAR, XBRL & Statement-Aware Extraction

- **Shared SEC Client** (`scripts/sec_client.py`): Enforces a thread-safe `RateLimiter` strictly below SEC's `10 req/s` aggregate limit, with bounded retries, exponential backoff, and SHA-256 disk caching.
- **Company Registry** (`scripts/sp500_registry.py`): Deduplicates multi-class shares by CIK, preserves historical membership in `company_registry_history`, and classifies `sector_profile` (`industrial`, `bank`, `insurer`, `reit`, `utility`).
- **Statement-Aware Parser** (`scripts/statement_xbrl.py`): Downloads `FilingSummary.xml`, `_pre.xml`, `_cal.xml`, `_lab.xml`, and instance XML once per accession. Identifies Consolidated Balance Sheet and Cash Flow roles, reconstructs `_cal.xml` arithmetic trees (`LiabilitiesCurrent = sum(weight * child)`), and resolves issuer extension tags via `_lab.xml` while keeping `OperatingLeaseLiabilityCurrent` and asset concepts excluded from debt.
- **Bulk FSDS Support** (`scripts/sector_financials.py`): Reuses `sub.txt`, `pre.txt`, `num.txt`, and `tag.txt` where available for ranked sector peer benchmarks.

## 4. Deterministic Verification & Guardrails

- **Current Debt Rules**:
  - `CD-STMT-DIRECT-001` / `CD-DIRECT-001`: Explicit consolidated `DebtCurrent` on the Balance Sheet.
  - `CD-STMT-CAL-001`: Exact `_cal.xml` decomposition of `LiabilitiesCurrent` where every non-zero child is unambiguously classified as debt or non-debt (`0` ambiguous children, exact balance-sheet equality).
  - `CD-STMT-BS-001`: Single unambiguous current-debt line item on unclassified Balance Sheets when no conflicting debt siblings exist.
  - `CD-SUM-002`: Disjoint subset balance-sheet reconciliation for `companyfacts` (`_disjoint_non_debt_candidates` in `scripts/ingest_company.py`).
- **CapEx Rules**:
  - `CAPEX-STMT-PPE-001` / `CAPEX-DIRECT-001`: Pure PP&E CapEx (`PaymentsToAcquirePropertyPlantAndEquipment`, `PaymentsToAcquireProductiveAssets`).
  - `CAPEX-REIT-001`: Single unambiguous REIT real-estate capital improvement or development concept (`PaymentsForCapitalImprovements` or `PaymentsToDevelopRealEstateAssets`).
  - `CAPEX-STMT-PARTIAL-001`: Bundled acquisitions (`PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets`, `PaymentsToAcquireRealEstate`) are stored as `partial_resolution` and never promoted to official PP&E CapEx.

## 5. DuckDB & Parquet Analytics

- `scripts/sp500_ingest.py` writes raw XBRL facts (`~4.99M` facts across `13,603` filings) and normalized quarterly metrics to Zstd-compressed Parquet under `.sector-cache/`, queried by DuckDB for sector coverage and distribution checks without bloating PostgreSQL.

## 6. PostgreSQL Schema & Effective Overlay Views

```mermaid
erDiagram
  company_registry ||--o{ company_quarterly_facts : "cik"
  company_quarterly_facts ||--o{ company_filing_versions : "cik, accession"
  exceptions ||--o{ evidence : "exception_id"
  exceptions ||--o{ resolutions : "exception_id"
  exceptions ||--o{ audit_history : "exception_id"
  exceptions ||--o{ exception_disputes : "exception_id"
  exceptions ||--o{ investigation_jobs : "exception_id"
```

- `public.company_quarterly_facts` stores raw extracted quarterly facts (never overwritten by investigations).
- `public.v_effective_company_quarterly_facts` joins `company_quarterly_facts` with `resolutions WHERE approval_status = 'approved'` so verified corrections propagate into `effective_current_debt_usd_m`, `effective_capex_quarter_usd_m`, `effective_cash_to_current_debt`, and `effective_free_cash_flow_usd_m`, while `partial_resolution` and `abstained` rows remain excluded.

## 7. Dagster Orchestration & Python Workers

- `scripts/dagster_investigation.py` defines `@op` graphs (`load_exception_target` -> `retrieve_trusted_evidence` -> `attempt_deterministic_resolution` -> `call_ai_investigation` -> `verify_and_record_outcome`) with exponential `RetryPolicy` and `RateLimitDeferredError`.
- `scripts/investigation_worker.py` polls `investigation_jobs` with `FOR UPDATE SKIP LOCKED`, heartbeats leases, and processes deferred anonymous comments independently (`--max-comments`).
- `scripts/batch_investigate.py` drains backlog exceptions in resumable, accession-grouped batches of 500 (`--mode deterministic`, `--mode statement`, `--mode ai`).

## 8. Groq's Actual Role & Measured Limitations

- **Role**: Optional semantic interpreter (`scripts/ai_investigation_prototype.py`) invoked only when deterministic rules fail. Python extracts and verifies every numerical value via `verify_proposal()`.
- **Measured Reality**: Free-tier Groq limits (`7,000` ITPM on `qwen/qwen3.8-27b`) restrict live AI throughput to ~1–2 calls per minute before `HTTP 429` cooldown deferral. Across `1` production test (`3,927` tokens) and `4` representative/Method-C calls (`17,327` tokens), Groq yielded `0` incremental verified recoveries compared to `3,796` verified recoveries from statement-aware deterministic XBRL parsing (`0` tokens).

## 9. Next.js Frontend & Bounded Backend APIs

- `GET /api/companies` (`credit-monitor-web/app/api/companies/route.ts`): Returns all `502` deduplicated companies (`~196 KB`) with sector, latest period, and universe summary.
- `GET /api/financials` (`credit-monitor-web/app/api/financials/route.ts`): Enforces `MAX_REPORTING_PAGE_SIZE = 2000` (`readReportingPage` in `lib/reporting.server.mjs`); the frontend (`app/page.tsx`) fetches only selected companies (defaulting to 5) and automatically paginates `offset` so no quarters are omitted.
- `GET /api/investigations/companies`: Aggregates mutually exclusive counts (`verified_count`, `confirmed_count`, `partial_count`, `insufficient_evidence_count`, `rejected_count`) rendered in `components/investigations-panel.tsx`.

## 10. GitHub Actions, Docker, Neon & Vercel

- `.github/workflows/refresh-ingested-companies.yml`: Runs every 6 hours (`23 */6 * * *`), executing `ingest_company.py --refresh-ingested` and `sp500_discovery.py` (which chains `run_deterministic_batch` and `run_statement_aware_batch`).
- `.github/workflows/investigation-worker.yml`: Runs once daily at `06:00 UTC` for bounded queued jobs and anonymous comment assessment (`--max-comments 5`).
- `.github/workflows/docker-release.yml`: Publishes multi-service images to GHCR on `v*` tags.
- `docker-compose.yml`: Self-hosted stack (`postgres`, `db-init`, `web`, `worker`) running with zero external credentials.

## 11. Transactions, Concurrency, Idempotency & Recovery

```mermaid
sequenceDiagram
  participant W as Python Worker
  participant PG as PostgreSQL
  participant SEC as SEC EDGAR
  W->>PG: SELECT ... FROM investigation_jobs FOR UPDATE SKIP LOCKED
  PG-->>W: Claimed job + lease_expires_at + claim_token
  W->>SEC: Fetch cached FilingSummary/_pre/_cal/_lab/instance
  W->>PG: Heartbeat lease every 15s
  W->>PG: persist_investigation_outcome() [BEGIN ... COMMIT]
  Note over PG: Upsert exceptions, evidence, resolutions, audit_history
```

- `claim_next_investigation_job` (`scripts/investigation_queue.py`) prevents duplicate claims across concurrent workers using `FOR UPDATE SKIP LOCKED` and lease expiration recovery.
- `persist_investigation_outcome` (`scripts/exception_persistence.py`) wraps exception, evidence, resolution, and `audit_history` writes in a single transaction and preserves already-`approved` resolutions.

## 12. Security, Rate Limits, Cost & Scaling Trade-offs

- **Zero-Cost Strategy**: Neon free tier (`103 MB` / `512 MB`), Vercel hobby tier, GitHub Actions public repo minutes, and free-tier Groq (with shared PostgreSQL `api_rate_limit_cooldowns`).
- **Security**: Localhost-only binding in `docker-compose.yml` (`127.0.0.1:3000`), internal-only Postgres, `default_transaction_read_only=on` for reporting pools (`reporting.server.mjs`), and `INVESTIGATION_ADMIN_TOKEN` gating for production admin actions.
