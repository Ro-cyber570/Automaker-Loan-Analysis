# FilingSignal Engineering & Interview Guide

## 1. Business Problem & Target Users

Corporate credit analysts and risk teams need consistent, auditable quarterly liquidity metrics (`cash`, `current debt`, `operating cash flow`, `CapEx`, `cash / current debt`) across public issuers. Standard SEC XBRL `companyfacts` feeds flatten primary financial statements with footnote breakdowns, causing missing or double-counted debt and CapEx figures. FilingSignal extracts verified metrics, flags unresolved gaps, recovers missing values via statement-aware XBRL linkbase verification, and publishes auditable overlays without overwriting raw filings.

## 2. Three-Minute Product Demonstration

1. **Overview (`https://filingsignal.vercel.app/`)**: Show the KPI strip (`502` available companies, `5` selected by default, `183` industries), searchable company selector (ticker, name, or CIK across all 502 issuers), and multi-quarter liquidity chart.
2. **Company Explorer**: Paginate across all 502 companies (`50` per page) using bounded `/api/financials` requests (`< 4.5 MB` Vercel limit) and inspect any issuer's full `2021–2026` history.
3. **Investigation Center**: Show mutually exclusive exception outcomes (`4,856` approved, `68` partial findings, `2,569` insufficient evidence, `0` open), expand a quarter to inspect its concise explanation, arithmetic breakdown, SEC source link, and anonymous discussion thread.
4. **Stress Simulation**: Select an issuer to run a 12-month cash shortfall projection driven by verified overlays (excluding unverified `partial_resolution` estimates).

## 3. Architecture Walkthrough

- **Ingestion**: `sp500_registry.py` + `sp500_discovery.py` + `sp500_ingest.py` + `ingest_company.py` fetch SEC `submissions` and `companyfacts` at `<= 8.5 req/s`, archive raw facts in Zstd Parquet (`~50.3 MB`), and upsert curated quarterly rows into PostgreSQL (`company_quarterly_facts`).
- **Statement-Aware Recovery**: `statement_xbrl.py` parses `FilingSummary.xml`, `_pre.xml`, `_cal.xml`, `_lab.xml`, and instance XML once per accession to reconstruct exact Balance Sheet and Cash Flow hierarchies.
- **Persistence & Overlays**: `exception_persistence.py` writes `exceptions`, `evidence`, `resolutions`, and `audit_history` transactionally; `v_effective_company_quarterly_facts` applies `approved` overlays dynamically.
- **Frontend**: Next.js App Router (`app/page.tsx`, `components/investigations-panel.tsx`, `lib/reporting.server.mjs`) serves `/api/companies` (`~196 KB`) and bounded `/api/financials` pages (`<= 2,000` rows/request).

## 4. Key Design Decisions & Alternatives Considered

| Decision | Alternative Considered | Why Chosen |
| --- | --- | --- |
| **Overlay view (`v_effective_company_quarterly_facts`)** | Updating `company_quarterly_facts` in place | Preserves raw extracted values (`original_*`) alongside verified overlays and immutable `audit_history`. |
| **Statement-aware `_cal.xml` / `_pre.xml` parsing** | Expanding hardcoded XBRL tag lists or batch-sending to Groq | Hardcoded lists cannot disambiguate footnote children from Balance Sheet subtotals; Groq free-tier (`7,000` ITPM) cannot process thousands of filings. |
| **Dedicated `/api/companies` directory + bounded `/api/financials`** | Loading all 11,320 rows into browser memory | Avoids Vercel's `4.5 MB` payload limit and slow initial renders while keeping all 502 companies searchable. |
| **DuckDB + Parquet for raw XBRL facts** | Storing 5M raw facts in PostgreSQL | Keeps Neon PostgreSQL at `103 MB` (well under the `512 MB` free tier). |

## 5. Engineering Challenges & Solutions

1. **Flattened `companyfacts` Double-Counting**: `companyfacts` mixes Balance Sheet subtotals (`AccruedLiabilitiesCurrent`) with footnote children (`EmployeeRelatedLiabilitiesCurrent`). Solved first via parent-child subset reconciliation (`ingest_company.py`) and then authoritatively via `_cal.xml` calculation trees (`statement_xbrl.py`), lifting industrial current-debt coverage from `40.3%` to **`78.3%`** with `0 / 100` mismatches on independent validation.
2. **Overview Directory Truncation (`87` vs `502` companies)**: Initial `fetch("/api/financials")` returned only the first `2,000` rows (`~87` companies). Solved by adding `/api/companies` (`readCompanyDirectory`) and automatic `offset` pagination for selected companies.
3. **Unbounded Backlog & Repeated Re-evaluation**: `investigation-worker.yml` originally processed 3 jobs/day and left evaluated-unresolved cases `open`. Solved with `run_statement_drain` (`batch_investigate.py`), accession-grouped batches of `500`, JSON checkpoints, and persisting evaluated-unresolved cases as `abstained` (`STMT-EVAL-UNRESOLVED-001`).

## 6. Financial Verification Methodology

- **Precision over Recall**: Every recovered current-debt figure must come from (1) explicit consolidated `DebtCurrent`, (2) an exact `_cal.xml` `LiabilitiesCurrent` decomposition with zero ambiguous children, or (3) a single unambiguous Balance Sheet current-debt line item.
- **Strict Exclusions**: `OperatingLeaseLiabilityCurrent`, asset concepts, gross principal vs carrying value mismatches, and bundled acquisitions (`PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets`) are never promoted to official metrics.

## 7. Measured Performance & Recovery Results

- **Universe**: `502` companies, `11,320` quarterly rows (`2021–2026`), `103 MB` Neon PostgreSQL storage.
- **Backlog Drain (`7,493` total exceptions)**: `4,856` `approved` (`4,830` incremental recoveries), `68` `partial_resolution`, `2,569` `abstained`, `0` `open`.
- **Coverage Gain (Phase 1 baseline -> Final)**: Industrial debt `40.3% -> 78.3%`, Utility debt `22.8% -> 55.8%`, REIT debt `4.6% -> 18.2%`, REIT CapEx `84.0%` (including `312` `CAPEX-REIT-001` recoveries).
- **Independent Validation**: `100 / 100` sampled statement-aware corrections matched original SEC filing calculations (`0` mismatches); `14 / 30` (`46.7%`) recovery on held-out unresolved exceptions with `0 / 15` false acceptances.

## 8. Honest Limitations

- `2,569` exceptions remain `abstained` due to genuinely non-disclosed current debt, unclassified REIT/financial balance sheets, or ambiguous combined liability lines.
- Free-tier Groq (`7,000` ITPM) limits LLM throughput to ~1–2 calls/minute and yielded `0` incremental recoveries in controlled testing.
- Independent 100-sample validation reflected the underlying exception distribution (`95` industrial, `4` utility, `1` REIT), with `11` amended/out-of-window rows not active in `v_effective_company_quarterly_facts`.

## 9. Technical Interview Q&A

- **Q: How do you prevent two workers from claiming the same investigation job?**
  `claim_next_investigation_job` in `scripts/investigation_queue.py` uses `SELECT ... FOR UPDATE SKIP LOCKED` with a `claim_token` and `lease_expires_at`, updated by a 15-second heartbeat thread in `scripts/investigation_worker.py`.
- **Q: How do you guarantee AI hallucinations cannot corrupt financial metrics?**
  Groq (`scripts/ai_investigation_prototype.py`) can only propose values citing trusted `EvidenceItem` IDs from `SecFilingToolbox`; `verify_proposal()` in Python independently checks existence, period, scope, and arithmetic before persistence, and `v_effective_company_quarterly_facts` only exposes `approved` resolutions.
- **Q: Why keep raw facts in Parquet instead of PostgreSQL?**
  `4.99M` raw facts compress to `50.3 MB` in Zstd Parquet (`DuckDB` queries in ~9–13s), keeping PostgreSQL at `103 MB` inside Neon's `512 MB` free tier.
