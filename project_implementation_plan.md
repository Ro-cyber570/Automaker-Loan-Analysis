# Corporate Credit Surveillance & XBRL Audit Platform — Implementation Plan

## 1. Objective & Success Criteria

Upgrade this SEC EDGAR multi-sector financial pipeline and Next.js dashboard (`credit-monitor-web`) into a **Corporate Credit Surveillance & Refinancing Risk Platform** built around a real credit-analyst workflow:

> **Core Analyst Workflow (Release 1):** Select a watchlist → ingest continuous company histories → detect material changes after new filings → inspect exact XBRL/filing evidence → export a traceable review record.
> **Scenario Analysis (Release 2):** Once metric definitions and verified coverage are reliable, layer on validated TTM credit ratios, a **Projected 12-Month Cash Shortfall** stress simulator, and versioned Point-in-Time (PIT) backtesting.

### Success Metrics (Replacing Arbitrary Coverage Quotas)
* **Verified Metric Coverage:** Track against the `sector-v4` baseline (129/300 review rows in `README.md`; recent FY2024–FY2025 progress in `credit-monitor-web/work/recovery-analysis.json`).
* **Recovery Accuracy:** Spot-checked agreement between recovered values and raw SEC filings.
* **Legitimately Unresolved Disclosures:** Preserve `data_status = "review"` whenever a filing is genuinely ambiguous or uses an unclassified balance sheet—never impute or guess.
* **Analyst Utility:** Measurable reduction in data-collection/reconciliation time and traceable provenance for every flagged borrower.

---

## 2. Current Workspace Baseline

* **Python ETL (`sector-v4`):**
  * `scripts/sector_financials.py` — Stdlib-only SEC bulk FSDS (`sub.txt`, `pre.txt`, `num.txt`) extractor with `Decimal` arithmetic, `companyfacts` cross-validation, `recovery_queue`, and `metric_coverage`.
  * `scripts/load_sector_data.py` — Transactional Neon loader (`pg_advisory_xact_lock`, SHA-256 readback checks, `is_selected` soft-rotation, `CREATE TABLE IF NOT EXISTS`).
  * `tests/test_sector_pipeline.py` — **16 passing tests** (`python -m unittest discover -s tests -v`).
* **Frontend & Server API (`credit-monitor-web`):**
  * Next.js 16 / React 19 / Recharts app (`credit-monitor-web/app/page.tsx`) with `overview`, `companies`, `quality`, and `sources` tabs.
  * Node.js API route (`credit-monitor-web/app/api/financials/route.ts`) reading `public.v_sector_financials` via `credit-monitor-web/lib/reporting.server.mjs` (read-only session: `default_transaction_read_only=on`).
  * Strict client validation in `credit-monitor-web/lib/financials.ts` (`normalizeRows()`) and offline preview data in `credit-monitor-web/lib/sec-snapshot.json`.
* **Neon Objects:** `public.sector_financials` (PK: `sic, ranking_year, cik, fiscal_quarter`, `CHECK (NOT is_selected OR revenue_rank > 0)`), `public.sector_dataset_loads`, and `public.v_sector_financials` (Power BI compatible).
* **Known Gaps & Stray Files:**
  * PACCAR (`75362`) segment split is implemented only in `cash_balance()`, not in `DEBT_PARTITIONS` (which currently covers only Ford `37996` and GM `1467858`).
  * Stray files to clean up: `.github/workflows/ded`, root file `and quarterly capex across SEC filings:`, and legacy workflows (`automaker-financials-stdlib.yml`, `load-to-neon.yml`).

---

## 3. Target Architecture (No Redundant FastAPI Layer)

Keep all Neon **reads** inside `credit-monitor-web`'s existing Next.js Node.js API routes using the read-only DB role. Use Python strictly where SEC parsing, `Decimal` validation, and transactional Neon writes run (GitHub Actions workflows or an isolated write-capable Python job).

```
[ credit-monitor-web (Next.js 16 / React 19) ]
   ├── Read API Routes (Read-Only Neon Role)
   │     ├── GET /api/financials         ──► public.v_sector_financials & company_quarterly_facts
   │     ├── GET /api/audit/[accession]  ──► public.sector_audit_queue + filing provenance
   │     └── GET /api/tickers/search     ──► Cached SEC company_tickers.json + SIC from submissions/sub.txt
   └── Dispatch API Route (Server-side GH_TOKEN, rate-limited)
         ├── POST /api/ingest/company    ──► Async Python GitHub Action (workflow_dispatch; single source of truth)
         └── POST /api/ingest/sector     ──► Async GitHub Actions workflow_dispatch (existing request_id pattern)
```

---

## 4. Release 1: Credit Analyst Monitoring Workflow

### Phase 1A: Repo Cleanup, Metric Basis Governance & Externalized Rules
**Target files:** `scripts/sector_financials.py`, `config/xbrl_mappings.json` (new), `scripts/load_sector_data.py`, `tests/test_sector_pipeline.py`

1. **Repo Cleanup:**
   * Delete `.github/workflows/ded` and stray root file `and quarterly capex across SEC filings:`.
   * Archive or remove legacy `automaker-financials-stdlib.yml` and `load-to-neon.yml` once confirmed unused.
2. **Externalize XBRL Rules (`config/xbrl_mappings.json`):**
   * Move `DEBT_PARTITIONS`, `DEBT_BALANCE_CHECKS`, and Chevron/PACCAR cash rules out of Python into a versioned JSON config. Bump `VERSION` to `sector-v5`.
3. **Define Explicit `metric_basis` Before Adding Fallbacks:**
   * Add `cash_basis`, `debt_basis`, `ocf_basis`, and `capex_basis` columns so alternative GAAP concepts (e.g., `CashAndCashEquivalentsExcludingTimeDeposits`, continuing-operations OCF, or CapEx including intangibles) are **never** silently blended with standard concepts in peer comparisons.
   * Require explicit basis compatibility checks before comparing or computing deltas across quarters.
4. **Strict Additive Debt & Zero-Debt Detection:**
   * In `current_debt()`, allow additive rollups of standard non-overlapping debt lines (`ShortTermBorrowings`, `LongTermDebtCurrent`, `CommercialPaper`, `NotesPayableCurrent`) only when reconciled against `LiabilitiesCurrent`.
   * **Zero-Debt Rule:** Infer `current_debt_usd_m = 0` **only** on a classified balance sheet where every current-liability line is accounted for, no unmapped/excluded dimensions exist, and debt is not embedded in an "Accrued and other liabilities" line. Otherwise keep `NULL` + `data_status = "review"`.
   * Document or individually verify compound `+` debt tags in `crosscheck_api()`.
5. **Persist Audit Queue in Neon:**
   * Load `validation.json`'s `recovery_queue` and `metric_coverage` into `public.sector_audit_queue` during `load_sector_data.py`.

### Phase 1B: Decoupled Schema & Captive-Finance Split
**Target files:** `scripts/sector_financials.py`, `scripts/load_sector_data.py`, `sql/migrations.sql` (new)

1. **Decouple Continuous Company History from Annual Sector Membership:**
   * Keep `public.sector_financials` and `public.v_sector_financials` intact for Power BI compatibility.
   * Add `public.company_quarterly_facts` keyed by `(cik, fiscal_year, fiscal_quarter)` so both **watchlist/ad-hoc companies** (no `revenue_rank`) and **rotating top-N companies** maintain uninterrupted quarterly histories.
   * Add `public.sector_annual_membership` to track annual SIC rankings independently.
   * Use explicit `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` migrations in `load_sector_data.py` for existing Neon databases.
2. **Persist Captive-Finance vs. Industrial Split:**
   * Persist `industrial_current_debt_usd_m`, `captive_finance_current_debt_usd_m`, and `industrial_cash_usd_m` alongside consolidated totals for Ford (`37996`) and GM (`1467858`).
   * Build and verify PACCAR (`75362`) debt partitioning (`FinancialServices` vs. `TruckPartsAndOther`) from scratch against its balance sheet before enabling it.

### Phase 1C: Watchlist, Change Detection, Provenance Drawer & Export (`credit-monitor-web`)
**Target files:** `credit-monitor-web/app/page.tsx`, `credit-monitor-web/lib/financials.ts`, `credit-monitor-web/lib/sec-snapshot.json`, `credit-monitor-web/app/api/**`

1. **Company & Sector Selection (Async Python GitHub Actions):**
   * Ticker autocomplete powered by SEC `company_tickers.json` enriched with SIC codes from `data.sec.gov/submissions/CIK{cik}.json` (or bulk `sub.txt`).
   * **Single-Company Ingestion (`POST /api/ingest/company`):** Dispatches an async Python GitHub Action (`workflow_dispatch`) so `credit-monitor-web` stays strictly read-only on Neon and all SEC XBRL parsing, `Decimal` math, and Neon writes stay in Python.
   * **Sector Ingestion (`POST /api/ingest/sector`):** Dispatches `.github/workflows/load-sectors-to-neon.yml` via GitHub Actions `workflow_dispatch` using the existing `request_id` polling pattern, with backend rate limits (max 1 concurrent dispatch, `top_n <= 10`).
2. **Change Detection & Filing Lag:**
   * Highlight QoQ/YoY liquidity deltas, newly triggered `review` flags, and `filing_lag_days` (`filing_date - period_end`) when new filings arrive.
3. **UI Upgrades (Extending `normalizeRows()` & `sec-snapshot.json`):**
   * **Click-to-Audit Provenance Drawer:** Displays exact `*_source_tag`, `*_basis`, `api_verified_fields`, `review` notes, `recovery_queue` candidates, and direct SEC EDGAR filing links.
   * **"Strip Captive Finance" Toggle:** Switch automaker/industrial views between consolidated and industrial-only liquidity.
   * **Export Review Record:** Download a structured CSV/JSON/Markdown analyst review memo for any flagged company with all source URLs and tags attached.

---

## 5. Release 2: Validated TTM Metrics, Stress Testing & Point-in-Time

### Phase 2A: 6 Credit Metrics & Strict 4-Quarter TTM Views
**Target files:** `scripts/sector_financials.py`, `scripts/load_sector_data.py`, `sql/views.sql` (new)

1. **Extract & YTD De-Cumulate 6 Solvency Fields:**
   * Balance sheet (`qtrs = 0`): `long_term_debt_usd_m` (`LongTermDebtNoncurrent`), `current_assets_usd_m` (`AssetsCurrent`), `current_liabilities_usd_m` (`LiabilitiesCurrent`).
   * Flow statements (apply same $Q_n = \text{YTD}_n - \text{YTD}_{n-1}$ differencing and concept-change guards used for OCF/CapEx): `ebit_usd_m` (`OperatingIncomeLoss`), `interest_expense_usd_m` (`InterestExpense`), `da_usd_m` (`DepreciationDepletionAndAmortization`).
2. **Strict TTM SQL View (`public.v_company_credit_metrics`):**
   * Query `public.company_quarterly_facts` (continuous history).
   * Compute TTM FCF, TTM EBIT, TTM EBITDA, Interest Coverage ($\text{TTM EBIT} / \text{TTM Interest Expense}$), and Net Debt / EBITDA **only** when **4 consecutive fiscal quarters** exist with compatible `metric_basis` values; otherwise return `NULL`.

### Phase 2B: Projected 12-Month Cash Shortfall Simulator
**Target files:** `credit-monitor-web/app/page.tsx`, `credit-monitor-web/lib/stress.ts` (new)

* Replace generic rankings with an explicitly defined credit event: **Projected 12-Month Cash Shortfall**.
* Display all model assumptions visibly in the UI:
  * Operating Cash Flow shock (`-50%` to `0%`)
  * CapEx floor assumption
  * Refinancing rate shock (`+0` to `+500 bps`) and principal rollover % on `current_debt_usd_m`
* Render companies with incomplete or `review` inputs in a separate **Coverage-Limited** section rather than silently omitting or misranking them.

### Phase 2C: True Point-in-Time (PIT) & Restatement Tracking
* **Versioned Storage:** Retain `10-K/A` and `10-Q/A` filings in an append-only history table to compute restatement deltas (`>1%`).
* **As-Of Date Queries:** Filter both quarterly facts (`filing_date <= as_of_date`) and annual peer membership (`revenue_filing_date <= as_of_date`) so historical simulations have zero look-ahead bias.
* **CI Safety:** Add Neon database branching on PRs in `.github/workflows/load-sectors-to-neon.yml`.

---

## 6. Non-Negotiable Engineering Guardrails

1. **Exact Arithmetic:** Python `Decimal` in extraction; PostgreSQL `numeric` in Neon; strict finite validation in `normalizeRows()`.
2. **No Silent Imputation or Basis Mixing:** Missing/ambiguous facts stay `NULL` with `data_status = "review"`. Never combine incompatible `metric_basis` definitions without an explicit rule.
3. **Transactional & Role Safety:** Preserve `pg_advisory_xact_lock`, SHA-256 readback checks, and read-only DB sessions for Next.js read routes.
4. **Regression Discipline:** Run `python -m unittest discover -s tests -v` (16+ tests) after every Python change and keep `credit-monitor-web/lib/sec-snapshot.json` in sync so offline preview mode never breaks.