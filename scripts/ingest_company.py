"""Ingest a single company's quarterly history from SEC submissions & companyfacts into Neon."""

import argparse
import json
import os
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import load_sector_data as loader
import sector_financials as data


def _extract_filings_from_block(block):
    forms = block.get("form", [])
    accessions = block.get("accessionNumber", [])
    filing_dates = block.get("filingDate", [])
    report_dates = block.get("reportDate", [])
    filings = []
    for form, accn, filed, report in zip(forms, accessions, filing_dates, report_dates):
        if form in ("10-K", "10-Q", "10-K/A", "10-Q/A") and accn and filed and report:
            filings.append(
                {
                    "form": form,
                    "accession": accn,
                    "filing_date": filed,
                    "period_end": report,
                }
            )
    return filings


def _extract_recent_filings(submissions):
    """Collect 10-K and 10-Q filings from recent and any archived SEC submissions blocks."""
    filings_root = submissions.get("filings", {})
    seen = set()
    filings = []
    blocks = [filings_root.get("recent", {}), *filings_root.get("archived_payloads", [])]
    for block in blocks:
        for item in _extract_filings_from_block(block):
            if item["accession"] not in seen:
                seen.add(item["accession"])
                filings.append(item)
    return filings


def fetch_submissions(cik, agent):
    return json.loads(
        data.fetch(f"https://data.sec.gov/submissions/CIK{cik}.json", agent).decode("utf8")
    )


def fetch_all_submissions(cik, agent, start_year, submissions=None):
    """Fetch primary submissions JSON and any archived submission files covering start_year."""
    if submissions is None:
        submissions = fetch_submissions(cik, agent)
    archive_files = submissions.get("filings", {}).get("files", [])
    archived_payloads = []
    for meta in archive_files:
        name = meta.get("name", "")
        if not name:
            continue
        filing_to = str(meta.get("filingTo") or "")
        to_year = int(filing_to[:4]) if filing_to[:4].isdigit() else None
        if to_year is not None and to_year < start_year - 1:
            continue
        payload = json.loads(
            data.fetch(f"https://data.sec.gov/submissions/{name}", agent).decode("utf8")
        )
        archived_payloads.append(payload)
    if archived_payloads:
        submissions.setdefault("filings", {})["archived_payloads"] = archived_payloads
    return submissions


def summarize_filing_availability(submissions, companyfacts):
    """Inspect SEC submissions & companyfacts to see what periodic 10-Q/10-K history exists."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    filing_dates = recent.get("filingDate", [])
    periodic = _extract_recent_filings(submissions)
    report_years = sorted(
        {int(f["period_end"][:4]) for f in periodic if f.get("period_end", "")[:4].isdigit()}
    )
    has_us_gaap = bool(companyfacts.get("facts", {}).get("us-gaap"))
    latest_form = forms[0] if forms else ""
    latest_filed = filing_dates[0] if filing_dates else ""
    return {
        "periodic_count": len(periodic),
        "earliest_year": report_years[0] if report_years else None,
        "latest_year": report_years[-1] if report_years else None,
        "has_us_gaap": has_us_gaap,
        "latest_form": latest_form,
        "latest_filing_date": latest_filed,
    }


def _resolve_fiscal_period(companyfacts, accession, period_end, form):
    """Verify fiscal (year, quarter) explicitly from SEC facts/durations without calendar-month guessing."""
    us_gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    dei = companyfacts.get("facts", {}).get("dei", {})
    probe_tags = (
        *data.OCF_TAGS,
        *data.REVENUE_TAGS,
        "NetIncomeLoss",
        "Assets",
        "LiabilitiesCurrent",
        "CashAndCashEquivalentsAtCarryingValue",
    )
    explicit_fps = set()
    explicit_fys = set()
    duration_quarters = set()

    for item in dei.get("DocumentFiscalPeriodFocus", {}).get("units", {}).get("pure", []):
        if item.get("accn") == accession and item.get("end") == period_end and item.get("val"):
            explicit_fps.add(str(item["val"]).upper())
    for item in dei.get("DocumentFiscalYearFocus", {}).get("units", {}).get("pure", []):
        if item.get("accn") == accession and item.get("end") == period_end and item.get("val"):
            explicit_fys.add(int(item["val"]))

    for tag in probe_tags:
        for item in us_gaap.get(tag, {}).get("units", {}).get("USD", []):
            if item.get("accn") != accession or item.get("end") != period_end:
                continue
            if item.get("fp"):
                explicit_fps.add(str(item["fp"]).upper())
            if item.get("fy"):
                explicit_fys.add(int(item["fy"]))
            if form == "10-Q" and item.get("start") and tag in (*data.OCF_TAGS, *data.REVENUE_TAGS, "NetIncomeLoss"):
                days = (date.fromisoformat(period_end) - date.fromisoformat(item["start"])).days
                if 50 <= days <= 125:
                    duration_quarters.add(1)
                elif 140 <= days <= 215:
                    duration_quarters.add(2)
                elif 230 <= days <= 305:
                    duration_quarters.add(3)

    quarter = None
    if form == "10-K":
        quarter = 4
    elif len(duration_quarters) == 1:
        quarter = next(iter(duration_quarters))
    else:
        q_fps = {int(fp[1]) for fp in explicit_fps if fp in ("Q1", "Q2", "Q3")}
        if len(q_fps) == 1:
            quarter = next(iter(q_fps))

    if quarter is None:
        return None, None
    fy = next(iter(explicit_fys)) if len(explicit_fys) == 1 else date.fromisoformat(period_end).year
    return fy, quarter


def _instant_fact(concepts, tag, accession, period_end):
    vals = {
        Decimal(str(v["val"]))
        for v in concepts.get(tag, {}).get("units", {}).get("USD", [])
        if v.get("accn") == accession and v.get("end") == period_end and v.get("start") is None
    }
    if len(vals) == 1:
        return next(iter(vals))
    return None


def _ytd_fact_with_start(concepts, tag, accession, period_end, quarter):
    min_days, max_days = {1: (50, 125), 2: (140, 215), 3: (230, 305), 4: (300, 400)}[quarter]
    matches = set()
    for v in concepts.get(tag, {}).get("units", {}).get("USD", []):
        if v.get("accn") != accession or v.get("end") != period_end or not v.get("start"):
            continue
        days = (date.fromisoformat(period_end) - date.fromisoformat(v["start"])).days
        if min_days <= days <= max_days:
            matches.add((Decimal(str(v["val"])), v["start"]))
    if len(matches) == 1:
        return next(iter(matches))
    return None, None


def _ytd_fact(concepts, tag, accession, period_end, quarter):
    return _ytd_fact_with_start(concepts, tag, accession, period_end, quarter)[0]


def _comparative_ytd_fact(concepts, tag, start_date, end_date, cik):
    if not start_date or not end_date:
        return None, None, None, None
    matches = []
    vals = set()
    for v in concepts.get(tag, {}).get("units", {}).get("USD", []):
        if (
            v.get("start") == start_date
            and v.get("end") == end_date
            and v.get("form") in ("10-Q", "10-K")
            and v.get("accn")
        ):
            val = Decimal(str(v["val"]))
            vals.add(val)
            matches.append((v.get("filed") or "9999-99-99", v["accn"], val))
    if len(vals) == 1:
        val = next(iter(vals))
        if val >= 0 and matches:
            filed, accn, _ = min(matches, key=lambda x: (x[0], x[1]))
            filed_date = None if filed == "9999-99-99" else filed
            comp_url = (
                f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}/{accn}-index.html"
            )
            return val, accn, filed_date, comp_url
    return None, None, None, None


def _resolve_cash_companyfacts(concepts, cik, accession, period_end):
    for entry in data.CASH_ENTRIES:
        val = _instant_fact(concepts, entry["tag"], accession, period_end)
        if val is not None:
            return val, entry["tag"], entry["basis"]
    override = data.CASH_OVERRIDES.get(cik.lstrip("0"))
    if override and override["type"] == "label_match_tag":
        for tag in override.get("tags") or [override["tag"]]:
            val = _instant_fact(concepts, tag, accession, period_end)
            if val is not None:
                return val, tag, override["basis"]
    return None, "", ""


_NON_DEBT_PARENT_CHILDREN = {
    "AccountsPayableAndAccruedLiabilitiesCurrent": {
        "AccountsPayableCurrent", "AccountsPayableTradeCurrent", "AccountsPayableOtherCurrent",
        "AccruedLiabilitiesCurrent", "OtherAccruedLiabilitiesCurrent", "EmployeeRelatedLiabilitiesCurrent",
        "AccruedSalariesCurrent", "AccruedBonusesCurrent", "AccruedMarketingCostsCurrent",
        "AccruedAdvertisingCurrent", "AccruedProfessionalFeesCurrent", "AccruedRoyaltiesCurrent",
        "AccruedInsuranceCurrent", "AccruedIncomeTaxesCurrent", "TaxesPayableCurrent",
        "InterestPayableCurrent", "DividendsPayableCurrent",
    },
    "AccountsPayableAndOtherAccruedLiabilitiesCurrent": {
        "AccountsPayableCurrent", "AccountsPayableTradeCurrent", "AccountsPayableOtherCurrent",
        "AccruedLiabilitiesCurrent", "OtherAccruedLiabilitiesCurrent",
    },
    "AccruedLiabilitiesAndOtherLiabilitiesCurrent": {
        "AccruedLiabilitiesCurrent", "OtherAccruedLiabilitiesCurrent", "OtherLiabilitiesCurrent",
        "EmployeeRelatedLiabilitiesCurrent", "AccruedIncomeTaxesCurrent", "OperatingLeaseLiabilityCurrent",
        "ContractWithCustomerLiabilityCurrent", "InterestPayableCurrent", "DividendsPayableCurrent",
        "DerivativeLiabilitiesCurrent", "AccruedMarketingCostsCurrent", "SalesAndExciseTaxPayableCurrent",
    },
    "AccruedExpensesAndOtherCurrentLiabilities": {
        "AccruedLiabilitiesCurrent", "OtherAccruedLiabilitiesCurrent", "OtherLiabilitiesCurrent",
        "EmployeeRelatedLiabilitiesCurrent", "AccruedIncomeTaxesCurrent", "OperatingLeaseLiabilityCurrent",
        "ContractWithCustomerLiabilityCurrent", "InterestPayableCurrent", "DividendsPayableCurrent",
        "DerivativeLiabilitiesCurrent", "AccruedMarketingCostsCurrent", "SalesAndExciseTaxPayableCurrent",
    },
    "AccruedExpensesAndOtherLiabilitiesCurrent": {
        "AccruedLiabilitiesCurrent", "OtherAccruedLiabilitiesCurrent", "OtherLiabilitiesCurrent",
        "EmployeeRelatedLiabilitiesCurrent", "AccruedIncomeTaxesCurrent", "OperatingLeaseLiabilityCurrent",
    },
    "AccruedLiabilitiesCurrent": {
        "EmployeeRelatedLiabilitiesCurrent", "AccruedEmployeeBenefitsCurrent", "AccruedBonusesCurrent",
        "AccruedSalesCommissionCurrent", "AccruedSalariesCurrent", "OtherAccruedLiabilitiesCurrent",
        "AccruedIncomeTaxesCurrent", "AccrualForTaxesOtherThanIncomeTaxesCurrent", "TaxesPayableCurrent",
        "SalesAndExciseTaxPayableCurrent", "OperatingLeaseLiabilityCurrent", "ContractWithCustomerLiabilityCurrent",
        "ContractWithCustomerRefundLiabilityCurrent", "InterestPayableCurrent", "DividendsPayableCurrent",
        "DerivativeLiabilitiesCurrent", "AccruedMarketingCostsCurrent", "AccruedAdvertisingCurrent",
        "AccruedProfessionalFeesCurrent", "AccruedRoyaltiesCurrent", "AccruedInsuranceCurrent",
        "RestructuringReserveCurrent", "ProductWarrantyAccrualClassifiedCurrent",
    },
    "OtherAccruedLiabilitiesCurrent": {
        "OperatingLeaseLiabilityCurrent", "AccruedIncomeTaxesCurrent", "InterestPayableCurrent",
        "DividendsPayableCurrent", "DerivativeLiabilitiesCurrent", "RestructuringReserveCurrent",
    },
    "OtherLiabilitiesCurrent": {
        "OtherSundryLiabilitiesCurrent", "OperatingLeaseLiabilityCurrent",
        "DerivativeLiabilitiesCurrent", "ContractWithCustomerLiabilityCurrent",
    },
    "ContractWithCustomerLiabilityCurrent": {"DeferredRevenueCurrent", "DeferredIncomeCurrent"},
    "EmployeeRelatedLiabilitiesCurrent": {"AccruedSalariesCurrent", "AccruedBonusesCurrent", "AccruedEmployeeBenefitsCurrent"},
}


def _disjoint_non_debt_candidates(concepts, accession, period_end, non_debt_tags, *, skip_tags=()):
    """Generate distinct valid non-debt current liability sums (parent-subtotal vs granular)."""
    skip = set(skip_tags)
    vals = {}
    for tag in non_debt_tags:
        if tag in skip:
            continue
        v = _instant_fact(concepts, tag, accession, period_end)
        if v is not None and v >= 0:
            vals[tag] = v
    if not vals:
        return []

    candidates: set[Decimal] = set()

    # Mode A: Granular (existing behavior: pop aggregate AP+Accrued when children exist)
    granular = dict(vals)
    if "AccountsPayableAndAccruedLiabilitiesCurrent" in granular and (
        "AccountsPayableCurrent" in granular or "AccruedLiabilitiesCurrent" in granular
    ):
        granular.pop("AccountsPayableAndAccruedLiabilitiesCurrent")
    if "AccountsPayableAndOtherAccruedLiabilitiesCurrent" in granular and (
        "AccountsPayableTradeCurrent" in granular or "AccountsPayableCurrent" in granular or "AccruedLiabilitiesCurrent" in granular
    ):
        granular.pop("AccountsPayableAndOtherAccruedLiabilitiesCurrent")
    if "ContractWithCustomerLiabilityCurrent" in granular and "DeferredRevenueCurrent" in granular:
        granular.pop("DeferredRevenueCurrent")
    candidates.add(sum(granular.values(), Decimal(0)))

    # Mode B: Top-level Balance Sheet subtotals (drop footnote children when parent subtotal is present)
    toplevel = dict(vals)
    for parent, children in _NON_DEBT_PARENT_CHILDREN.items():
        if parent in toplevel:
            for child in children:
                toplevel.pop(child, None)
    candidates.add(sum(toplevel.values(), Decimal(0)))

    # Mode C: Top-level keeping AccruedIncomeTaxesCurrent / DividendsPayableCurrent (common separate BS lines)
    toplevel_with_tax_div = dict(vals)
    for parent, children in _NON_DEBT_PARENT_CHILDREN.items():
        if parent in toplevel_with_tax_div:
            for child in children:
                if child not in ("AccruedIncomeTaxesCurrent", "DividendsPayableCurrent", "OperatingLeaseLiabilityCurrent"):
                    toplevel_with_tax_div.pop(child, None)
    candidates.add(sum(toplevel_with_tax_div.values(), Decimal(0)))

    # Mode D: Granular without OperatingLeaseLiabilityCurrent when OtherAccrued/Accrued/OtherLiabilities is present
    if "OperatingLeaseLiabilityCurrent" in granular and any(
        t in granular for t in ("OtherAccruedLiabilitiesCurrent", "AccruedLiabilitiesCurrent", "OtherLiabilitiesCurrent")
    ):
        no_lease = dict(granular)
        no_lease.pop("OperatingLeaseLiabilityCurrent", None)
        candidates.add(sum(no_lease.values(), Decimal(0)))

    return sorted(candidates)


def _disjoint_non_debt_sum(concepts, accession, period_end, non_debt_tags, *, skip_tags=()):
    """Sum non-debt current liabilities without double-counting aggregate vs child tags."""
    cands = _disjoint_non_debt_candidates(concepts, accession, period_end, non_debt_tags, skip_tags=skip_tags)
    return (cands[0], True) if cands else (Decimal(0), False)


def _resolve_debt_companyfacts(concepts, accession, period_end):
    total_tags = data.MAPPINGS["debt_rules"]["total_tags"]
    totals = {}
    for tag in total_tags:
        val = _instant_fact(concepts, tag, accession, period_end)
        if val is not None:
            totals.setdefault(val, set()).add(tag)
    if len(totals) == 1:
        val, tags = next(iter(totals.items()))
        return val, sorted(tags)[0], "consolidated_current_debt", ""
    if totals:
        return None, "", "", "conflicting consolidated current debt totals"
    # Additive or zero-debt reconciliation against LiabilitiesCurrent using disjoint component sets
    liab_cur = _instant_fact(concepts, "LiabilitiesCurrent", accession, period_end)
    if liab_cur is not None and liab_cur >= 0:
        non_debt_tags = data.MAPPINGS["debt_rules"]["non_debt_current_liability_tags"]
        ambiguous_tags = set(data.MAPPINGS["debt_rules"]["ambiguous_other_liability_tags"])
        disjoint_sets = [
            ("ShortTermBorrowings", "LongTermDebtAndCapitalLeaseObligationsCurrent", "CommercialPaper", "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "NotesPayableCurrent", "NotesAndLoansPayableCurrent", "LoansPayableCurrent"),
            ("ShortTermBorrowings", "LongTermDebtAndCapitalLeaseObligationsCurrent", "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "NotesPayableCurrent", "NotesAndLoansPayableCurrent", "LoansPayableCurrent"),
            ("ShortTermBorrowings", "LongTermDebtAndFinanceLeasesCurrent", "CommercialPaper", "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "NotesPayableCurrent", "NotesAndLoansPayableCurrent", "LoansPayableCurrent"),
            ("ShortTermBorrowings", "LongTermDebtCurrent", "FinanceLeaseLiabilityCurrent", "CommercialPaper", "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "NotesPayableCurrent", "NotesAndLoansPayableCurrent", "LoansPayableCurrent"),
            ("ShortTermBorrowings", "LongTermDebtCurrent", "FinanceLeaseLiabilityCurrent", "ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent", "NotesPayableCurrent", "NotesAndLoansPayableCurrent", "LoansPayableCurrent"),
        ]
        non_debt_cands = _disjoint_non_debt_candidates(concepts, accession, period_end, non_debt_tags)
        reconciled = {}
        for dset in disjoint_sets:
            parts = {}
            for tag in dset:
                v = _instant_fact(concepts, tag, accession, period_end)
                if v is not None and v >= 0:
                    parts[tag] = v
            if parts:
                debt_sum = sum(parts.values())
                for non_debt in non_debt_cands:
                    if debt_sum + non_debt == liab_cur:
                        reconciled.setdefault(debt_sum, "+".join(sorted(parts)))
        if len(reconciled) == 1:
            debt_sum, tags_str = next(iter(reconciled.items()))
            return debt_sum, tags_str, "additive_current_debt", ""
        if len(reconciled) > 1:
            return None, "", "", "conflicting additive current debt reconciliations"

        has_any_debt_tag = any(
            _instant_fact(concepts, tag, accession, period_end) is not None
            for tag in data.MAPPINGS["debt_rules"]["additive_tags"]
        )
        if not has_any_debt_tag:
            strict_non_debt, found_non_debt = _disjoint_non_debt_sum(
                concepts, accession, period_end, non_debt_tags, skip_tags=ambiguous_tags
            )
            if any(_instant_fact(concepts, tag, accession, period_end) is not None for tag in ambiguous_tags):
                found_non_debt = False
            ltd_total = _instant_fact(concepts, "LongTermDebt", accession, period_end)
            ltd_noncur = _instant_fact(concepts, "LongTermDebtNoncurrent", accession, period_end)
            ltd_ok = (ltd_total is None or ltd_noncur is None or ltd_total == ltd_noncur)
            ap = _instant_fact(concepts, "AccountsPayableCurrent", accession, period_end)
            accr = _instant_fact(concepts, "AccruedLiabilitiesCurrent", accession, period_end)
            ap_accr_reconciles = (
                ap is not None
                and accr is not None
                and ltd_total is not None
                and ltd_noncur is not None
                and ltd_total == ltd_noncur
                and ap + accr == liab_cur
            )
            if (found_non_debt and ltd_ok and strict_non_debt == liab_cur) or ap_accr_reconciles:
                return Decimal(0), "none", "zero_debt_reconciled", ""
    return (
        None,
        "",
        "",
        "current debt mapping requires review (companyfacts lacks presentation linkbase); inspect filing or run sector extraction",
    )


def build_company_rows(submissions, companyfacts, start_year, end_year, agent=None):
    """Build validated quarterly rows and audit queue entries from SEC JSON payloads."""
    filings = _extract_recent_filings(submissions)
    originals, amendments = [], []
    for filing in filings:
        (amendments if filing["form"].endswith("/A") else originals).append(filing)
    rows, audit_items = _build_company_rows(submissions, companyfacts, start_year, end_year, agent, originals)
    original_periods = {row["period_end"]: row for row in rows}
    for amendment in amendments:
        original = original_periods.get(amendment["period_end"])
        if original is None or amendment["filing_date"] < original["filing_date"]:
            continue
        context = [
            filing for filing in originals
            if filing["period_end"] < amendment["period_end"] and filing["filing_date"] <= amendment["filing_date"]
        ]
        amended_rows, amended_audit = _build_company_rows(
            submissions, companyfacts, original["fiscal_year"], original["fiscal_year"],
            None, [*context, dict(amendment, fiscal_year=original["fiscal_year"],
                                  fiscal_quarter=original["fiscal_quarter"])],
        )
        rows.extend(row for row in amended_rows if row["accession"] == amendment["accession"])
        audit_items.extend(item for item in amended_audit if item["accession"] == amendment["accession"])
    return rows, audit_items


def _build_company_rows(submissions, companyfacts, start_year, end_year, agent, filings):
    cik = str(int(submissions["cik"])).zfill(10)
    company = submissions.get("name") or companyfacts.get("entityName") or f"CIK {cik}"
    sic = str(submissions.get("sic") or "").zfill(4)
    industry = submissions.get("sicDescription") or "UNCLASSIFIED"
    concepts = companyfacts.get("facts", {}).get("us-gaap", {})
    # Deduplicate by (fiscal_year, fiscal_quarter), preferring earliest original filing
    by_quarter = {}
    for f in sorted(filings, key=lambda x: (x["filing_date"], x["accession"])):
        period_end = f["period_end"]
        if f["form"].endswith("/A"):
            fy, q = f["fiscal_year"], f["fiscal_quarter"]
        else:
            fy, q = _resolve_fiscal_period(companyfacts, f["accession"], period_end, f["form"])
        if q is None or fy is None:
            continue
        if not start_year <= fy <= end_year:
            continue
        key = (fy, q)
        if key not in by_quarter:
            by_quarter[key] = dict(f, fiscal_year=fy, fiscal_quarter=q)

    rows = []
    audit_items = []
    million = lambda value: None if value is None else value / Decimal(1_000_000)

    years = sorted({fy for fy, _ in by_quarter})
    for fy in years:
        prior_solvency = {}
        prior_capex_date = None
        prior_ocf, prior_capex = Decimal(0), Decimal(0)
        prior_ocf_tag, prior_ocf_basis = None, None
        prior_capex_tag, prior_capex_basis = None, None
        for q in range(1, 5):
            item = by_quarter.get((fy, q))
            if item is None:
                prior_solvency.clear()
                prior_capex_date = None
                prior_ocf, prior_capex = None, None
                prior_ocf_tag, prior_ocf_basis = None, None
                prior_capex_tag, prior_capex_basis = None, None
                continue
            accn = item["accession"]
            period_end = item["period_end"]
            filing_url = (
                f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}/{accn}-index.html"
            )
            review = []
            cash, cash_tag, cash_basis = _resolve_cash_companyfacts(concepts, cik, accn, period_end)
            industrial_cash, industrial_cash_source = data.filing_industrial_cash(
                {"cik": cik, "period": period_end.replace("-", ""), "adsh": accn}, cash, agent
            )

            ocf, ocf_tag, ocf_basis, ytd_start = None, "", "", None
            for entry in data.OCF_ENTRIES:
                val, start_str = _ytd_fact_with_start(concepts, entry["tag"], accn, period_end, q)
                if val is not None:
                    ocf, ocf_tag, ocf_basis, ytd_start = val, entry["tag"], entry["basis"], start_str
                    break

            capex, capex_tag, capex_basis = None, "", ""
            capex_src_accn, capex_src_date, capex_src_url = None, None, None
            for entry in data.CAPEX_ENTRIES:
                val = _ytd_fact(concepts, entry["tag"], accn, period_end, q)
                if val is not None and val >= 0:
                    capex, capex_tag, capex_basis = val, entry["tag"], entry["basis"]
                    capex_src_accn, capex_src_date, capex_src_url = accn, item["filing_date"], filing_url
                    break
            if capex is None and ytd_start and not item["form"].endswith("/A"):
                for entry in data.CAPEX_ENTRIES:
                    val, comp_accn, comp_date, comp_url = _comparative_ytd_fact(
                        concepts, entry["tag"], ytd_start, period_end, cik
                    )
                    if val is not None:
                        capex, capex_tag, capex_basis = val, entry["tag"], entry["basis"]
                        capex_src_accn, capex_src_date, capex_src_url = comp_accn, comp_date, comp_url
                        break

            debt, debt_tags, debt_basis, debt_issue = _resolve_debt_companyfacts(
                concepts, accn, period_end
            )
            solvency = {}
            for metric, tag in data.SOLVENCY_BALANCES.items():
                value = _instant_fact(concepts, tag, accn, period_end)
                solvency[f"{metric}_usd_m"] = million(value if value is None or value >= 0 else None)
            for metric, (tag, _) in data.SOLVENCY_FLOWS.items():
                value, start = _ytd_fact_with_start(concepts, tag, accn, period_end, q)
                prior, prior_start = prior_solvency.get(metric, (None, None))
                prior_solvency[metric] = (value, start)
                if q == 1:
                    prior, prior_start = Decimal(0), start
                solvency[f"{metric}_usd_m"] = million(
                    None if value is None or prior is None or start != prior_start else value - prior
                )
            if debt_issue:
                review.append(debt_issue)
            for name, val in [
                ("cash", cash),
                ("operating cash flow YTD", ocf),
                ("capital spending YTD", capex),
            ]:
                if val is None:
                    review.append(name + " mapping requires review")

            ocf_q = None if ocf is None or prior_ocf is None else ocf - prior_ocf
            if q > 1 and ocf_q is not None and (ocf_tag != prior_ocf_tag or ocf_basis != prior_ocf_basis):
                ocf_q = None
                review.append("operating cash flow concept or basis changed between YTD filings")
            capex_q = None if capex is None or prior_capex is None else capex - prior_capex
            if q > 1 and capex_q is not None and (capex_tag != prior_capex_tag or capex_basis != prior_capex_basis):
                capex_q = None
                review.append("capital spending concept changed between YTD filings")
            prior_ocf_tag, prior_ocf_basis = ocf_tag, ocf_basis
            prior_capex_tag, prior_capex_basis = capex_tag, capex_basis
            if capex_q is not None and capex_q < 0:
                review.append("negative quarterly capital spending requires review")
            if (ocf is not None and prior_ocf is None) or (capex is not None and prior_capex is None):
                review.append("prior YTD input unavailable")
            prior_ocf, prior_capex = ocf, capex
            available_date = max(filter(None, (item["filing_date"], capex_src_date, prior_capex_date if capex_q is not None else None)))
            prior_capex_date = capex_src_date

            verified = [
                f
                for f, v in [
                    ("cash_usd_m", cash),
                    ("current_debt_usd_m", debt),
                    ("ocf_ytd_usd_m", ocf),
                    ("capex_ytd_usd_m", capex if capex_src_accn == accn else None),
                ]
                if v is not None
            ]
            row = {
                "cik": cik,
                "company": company,
                "sic": sic,
                "industry": industry,
                "fiscal_year": fy,
                "fiscal_quarter": q,
                "period_end": period_end,
                "accession": accn,
                "filing_date": item["filing_date"],
                "filing_form": item["form"],
                "available_date": available_date,
                "filing_url": filing_url,
                "cash_usd_m": million(cash),
                "current_debt_usd_m": million(debt),
                "cash_to_current_debt": cash / debt if cash is not None and debt else None,
                "industrial_cash_usd_m": million(industrial_cash),
                "industrial_cash_source": industrial_cash_source,
                "industrial_current_debt_usd_m": None,
                "captive_finance_current_debt_usd_m": None,
                "ocf_ytd_usd_m": million(ocf),
                "capex_ytd_usd_m": million(capex),
                "ocf_quarter_usd_m": million(ocf_q),
                "capex_quarter_usd_m": million(capex_q),
                "free_cash_flow_usd_m": million(
                    None if ocf_q is None or capex_q is None else ocf_q - capex_q
                ),
                "cash_source_tag": cash_tag,
                "debt_source_tags": debt_tags,
                "ocf_source_tag": ocf_tag,
                "capex_source_tag": capex_tag,
                "capex_source_accession": capex_src_accn,
                "capex_source_filing_date": capex_src_date,
                "capex_source_url": capex_src_url,
                "cash_basis": cash_basis,
                "debt_basis": debt_basis,
                "ocf_basis": ocf_basis,
                "capex_basis": capex_basis,
                "api_verified_fields": ",".join(verified),
                "data_status": "review" if review else "complete",
                "review": "; ".join(review),
            }
            rows.append(row | solvency)
            for field, val in [
                ("cash_usd_m", cash),
                ("current_debt_usd_m", debt),
                ("ocf_ytd_usd_m", ocf),
                ("capex_ytd_usd_m", capex),
            ]:
                if val is None:
                    audit_items.append(
                        {
                            "sic": sic,
                            "cik": cik,
                            "company": company,
                            "accession": accn,
                            "period_end": period_end,
                            "field": field,
                            "filing_url": filing_url,
                            "review": row["review"],
                            "next_step": "inspect_filing_definition_or_note",
                            "candidates": [],
                        }
                    )
    return rows, audit_items


def load_company(url, cik, rows, audit_items, run_id):
    import psycopg

    sig = f"company-ingest:{cik}"
    connect_kwargs = {"connect_timeout": 30} if "sslmode=disable" in url else {"sslmode": "require", "connect_timeout": 30}
    with psycopg.connect(url, **connect_kwargs) as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='120s'")
            cur.execute("SET LOCAL lock_timeout='30s'")
            cur.execute("SELECT pg_advisory_xact_lock(731904263)")
            loader.apply_migrations(cur)
            loader.upsert_company_quarterly_facts(cur, rows, run_id, source_mode="company_ingest")
            cur.execute("DELETE FROM public.sector_audit_queue WHERE dataset_signature=%s", (sig,))
            if audit_items:
                cur.executemany(
                    """
                    INSERT INTO public.sector_audit_queue (
                      dataset_signature, sic, cik, company, accession, period_end,
                      field, filing_url, review, next_step, candidates
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (dataset_signature, accession, field) DO UPDATE SET
                      sic=EXCLUDED.sic, company=EXCLUDED.company, period_end=EXCLUDED.period_end,
                      filing_url=EXCLUDED.filing_url, review=EXCLUDED.review,
                      next_step=EXCLUDED.next_step, candidates=EXCLUDED.candidates, loaded_at=now()
                    """,
                    [
                        (
                            sig,
                            item["sic"],
                            item["cik"],
                            item["company"],
                            item["accession"],
                            item["period_end"],
                            item["field"],
                            item["filing_url"],
                            item["review"],
                            item["next_step"],
                            json.dumps(item["candidates"]),
                        )
                        for item in audit_items
                    ],
                )
            loader.create_reporting_views(cur)


def ingest_company(url, cik, agent, start_year, end_year, run_id, submissions=None, pending=None):
    submissions = fetch_all_submissions(cik, agent, start_year, submissions)
    companyfacts = json.loads(
        data.fetch(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", agent).decode("utf8")
    )
    availability = summarize_filing_availability(submissions, companyfacts)
    company_name = submissions.get("name") or companyfacts.get("entityName") or f"CIK {cik}"
    if availability["periodic_count"] == 0 or not availability["has_us_gaap"]:
        latest_desc = (
            f" (latest SEC filing: {availability['latest_form']} on {availability['latest_filing_date']})"
            if availability["latest_form"]
            else ""
        )
        data.note(
            f"No 10-Q or 10-K US-GAAP disclosures found for CIK {cik} ({company_name}) yet{latest_desc}. "
            "SEC data will be available after the issuer's first 10-Q or 10-K filing."
        )
        return
    effective_start = start_year
    if availability["earliest_year"] and availability["earliest_year"] > start_year:
        effective_start = availability["earliest_year"]
        data.note(
            f"SEC 10-Q/10-K disclosures for CIK {cik} ({company_name}) begin in {effective_start} "
            f"(requested {start_year}); fetching as far back as SEC has disclosed ({effective_start}–{end_year})."
        )
    rows, audit_items = build_company_rows(submissions, companyfacts, effective_start, end_year, agent)
    if not rows:
        data.note(
            f"No quarterly 10-Q/10-K US-GAAP observations found for CIK {cik} ({company_name}) in {effective_start}–{end_year}. "
            f"Available SEC periodic report years: {availability['earliest_year']}–{availability['latest_year']}."
        )
        return
    if pending is not None and pending.isdisjoint(row["accession"] for row in rows):
        data.note(f"CIK {cik}: new filings do not have usable quarterly facts yet; will check again.")
        return
    load_company(url, cik, rows, audit_items, run_id)
    amendments = sum(row["filing_form"].endswith("/A") for row in rows)
    data.note(
        f"Ingested {len(rows) - amendments} quarterly observations and archived {amendments} "
        f"amendments for CIK {cik} ({company_name})."
    )


def refresh_ingested(url, agent, run_id):
    import psycopg

    with psycopg.connect(url, sslmode="require", connect_timeout=30) as conn:
        tracked = conn.execute("""
            WITH tracked_facts AS (
              SELECT cik, fiscal_year, period_end FROM public.company_quarterly_facts
              WHERE source_mode = 'company_ingest'
              UNION ALL
              SELECT cik, fiscal_year, period_end FROM public.company_filing_versions
              WHERE source_mode = 'company_ingest'
            )
            SELECT tracked.cik, tracked.start_year, tracked.first_period,
                   ARRAY(SELECT DISTINCT accession FROM public.company_filing_versions AS v
                         WHERE v.cik = tracked.cik)
            FROM (
              SELECT cik, min(fiscal_year) AS start_year, min(period_end) AS first_period
              FROM tracked_facts GROUP BY cik
            ) AS tracked
            ORDER BY tracked.cik
        """).fetchall()

    failures = []
    data.note(f"Checking recent SEC filings for {len(tracked)} ingested companies.")
    for cik, start_year, first_period, accessions in tracked:
        try:
            refresh_company(url, cik.zfill(10), agent, start_year, first_period, accessions, run_id)
        except Exception as exc:
            data.note(f"CIK {cik}: refresh failed ({type(exc).__name__}).")
            failures.append(cik)
    if failures:
        raise RuntimeError(f"Could not refresh {len(failures)} companies: {', '.join(failures)}")


def refresh_company(url, cik, agent, start_year, first_period, accessions, run_id):
    submissions = fetch_submissions(cik, agent)
    # shortcut: scans the SEC recent submissions window, use archives for older gaps.
    pending = {
        filing["accession"] for filing in _extract_recent_filings(submissions)
        if date.fromisoformat(filing["period_end"]) >= first_period
    }.difference(accessions)
    if pending:
        ingest_company(url, cik, agent, start_year, date.today().year + 1, run_id, submissions, pending)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--cik")
    mode.add_argument("--refresh-ingested", action="store_true")
    parser.add_argument("--start-year", type=int, default=2021)
    parser.add_argument("--end-year", type=int, default=date.today().year)
    parser.add_argument("--run-id", type=int, default=int(os.environ.get("GITHUB_RUN_ID", "0")))
    args = parser.parse_args()
    if args.cik is not None and not re.fullmatch(r"[0-9]{1,10}", args.cik.strip()):
        raise ValueError("Enter a numeric SEC CIK (1-10 digits).")
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if "@" not in agent or "\n" in agent or "\r" in agent:
        raise ValueError("Set SEC_USER_AGENT to a project name and contact email.")
    url = os.environ.get("NEON_DATABASE_URL", "").strip()
    if not url:
        raise ValueError("Set the NEON_DATABASE_URL Actions secret.")

    if args.refresh_ingested:
        refresh_ingested(url, agent, args.run_id)
    else:
        ingest_company(url, args.cik.strip().zfill(10), agent, args.start_year, args.end_year, args.run_id)


if __name__ == "__main__":
    main()
