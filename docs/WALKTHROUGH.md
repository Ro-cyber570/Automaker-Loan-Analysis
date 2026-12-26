# FilingSignal End-to-End Financial Observation Walkthrough

This walkthrough traces two real, verified observations in FilingSignal from SEC EDGAR filing discovery through deterministic/statement-aware verification, PostgreSQL overlay publication, and live UI rendering.

---

## Example 1: Ford Motor Company (`CIK 0000037996`) — Primary-Statement Extraction & Captive-Finance Split

1. **SEC Discovery & Ingestion (`scripts/ingest_company.py`, `scripts/sector_financials.py`)**:
   - Ford's `10-Q` / `10-K` filings (`SIC 3711`) are discovered from SEC EDGAR `submissions/CIK0000037996.json` and parsed into `company_quarterly_facts` with accession provenance in `company_filing_versions`.
   - `sector_financials.resolve_current_debt` and `resolve_supplemental_industrial_cash` extract consolidated `current_debt_usd_m` (`DebtCurrent`) and, where disclosed in segment/supplemental schedules, industrial-only cash and current debt excluding Ford Credit (`captive finance`).
2. **Verification & Normalization (`credit-monitor-web/lib/financials.ts`)**:
   - `effectiveLiquidity(row, stripCaptive)` computes `cash_to_current_debt` using consolidated values by default, or industrial-only split fields when **Strip captive finance** is toggled in Overview / Company Explorer.
   - `shortfall` in `StressPanel` (`credit-monitor-web/components/stress-panel.tsx`) uses trailing-twelve-month OCF, CapEx floor, cash, and consolidated current debt across consecutive compatible quarters.
3. **Visualization**:
   - Selecting Ford (`0000037996`) in Overview or Company Explorer fetches `/api/financials?ciks=0000037996&limit=2000` (`23` quarterly observations, `2021–2026`), plotting liquidity trends and surfacing filing audit links in the detail drawer.

---

## Example 2: Baxter International Inc. (`BAX`, `CIK 0000010456`, `2026-09-30`) — Statement-Aware Recovery & Overlay Propagation

1. **Why Initial Ingestion Flagged an Exception**:
   - In `companyfacts` JSON, Baxter's `2026-09-30` filing (`0001628280-26-068278`) flattened Balance Sheet subtotals together with footnote breakdowns (`ContractWithCustomerLiabilityCurrent`, etc.), causing naive `LiabilitiesCurrent` summation to mismatch.
   - `sp500_ingest.py` preserved `current_debt_usd_m = NULL` (`data_status = 'review'`) in `company_quarterly_facts` and opened an exception in `public.exceptions`.
2. **Statement-Aware Extraction (`scripts/statement_xbrl.py`)**:
   - `fetch_filing_statement_bundle('0000010456', '0001628280-26-068278')` downloaded and cached `FilingSummary.xml`, `_pre.xml`, `_cal.xml`, `_lab.xml`, and `_htm.xml` once.
   - `FilingSummary.xml` identified the Consolidated Balance Sheet role (`Statements`).
   - `_cal.xml` explicitly defined `LiabilitiesCurrent` (`$3,809M`) as the sum of `AccountsPayableCurrent ($1,024M) + AccruedLiabilitiesCurrent ($1,941M) + LongTermDebtAndCapitalLeaseObligationsCurrent ($844M)`.
   - `verify_current_debt_from_statement` verified exact Balance Sheet equality (`1,024 + 1,941 + 844 == 3,809`) with zero ambiguous children, producing `844 USD_M` (`rule_id = CD-STMT-CAL-001` / `additive_current_debt`).
3. **Transactional Persistence & Auto-Publication (`scripts/exception_persistence.py`)**:
   - `persist_investigation_outcome(..., auto_publish=True)` wrote the cited SEC evidence (`evidence`), recorded an `approved` row in `resolutions`, updated `exceptions.investigation_status = 'approved'`, and appended an immutable `audit_history` entry.
4. **Effective View & Live Dashboard Propagation**:
   - `public.v_effective_company_quarterly_facts` joined Baxter's `2026-09-30` row with the approved resolution, setting `effective_current_debt_usd_m = 844`, `debt_overlay_applied = TRUE`, and `effective_cash_to_current_debt = 2.340047393364929`.
   - Live `GET /api/financials?ciks=0000010456&limit=2000` returns `debt_overlay_applied: true` and `current_debt_usd_m: 844`, automatically updating Overview charts, Company Explorer metrics, Investigation Center summaries, and Stress Simulation inputs while keeping `original_current_debt_usd_m` intact for auditability.
