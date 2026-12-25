"""Statement-aware SEC EDGAR XBRL parser and verifier (FilingSummary, _pre, _cal, _lab, instance)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import json
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sec_client

USD_MILLION = Decimal("1000000")

DEBT_TAGS_EXACT = {
    "DebtCurrent",
    "LongTermDebtCurrent",
    "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "LongTermDebtAndFinanceLeasesCurrent",
    "ShortTermBorrowings",
    "CommercialPaper",
    "ConvertibleDebtCurrent",
    "ConvertibleNotesPayableCurrent",
    "NotesPayableCurrent",
    "NotesAndLoansPayableCurrent",
    "LoansPayableCurrent",
    "LinesOfCreditCurrent",
    "OtherShortTermBorrowings",
    "FinanceLeaseLiabilityCurrent",
    "CapitalLeaseObligationsCurrent",
}

NON_DEBT_TAGS_EXACT = {
    "AccountsPayableCurrent",
    "AccountsPayableTradeCurrent",
    "AccountsPayableOtherCurrent",
    "AccountsPayableRelatedPartiesCurrent",
    "AccountsPayableAndAccruedLiabilitiesCurrent",
    "AccountsPayableAndOtherAccruedLiabilitiesCurrent",
    "AccruedLiabilitiesCurrent",
    "AccruedAndOtherCurrentLiabilities",
    "AccruedLiabilitiesAndOtherLiabilitiesCurrent",
    "AccruedExpensesAndOtherCurrentLiabilities",
    "AccruedExpensesAndOtherLiabilitiesCurrent",
    "OtherAccruedLiabilitiesCurrent",
    "OtherLiabilitiesCurrent",
    "OtherSundryLiabilitiesCurrent",
    "EmployeeRelatedLiabilitiesCurrent",
    "OtherEmployeeRelatedLiabilitiesCurrent",
    "AccruedEmployeeBenefitsCurrent",
    "AccruedSalariesCurrent",
    "AccruedBonusesCurrent",
    "AccruedSalesCommissionCurrent",
    "DeferredCompensationLiabilityCurrent",
    "AccruedIncomeTaxesCurrent",
    "AccrualForTaxesOtherThanIncomeTaxesCurrent",
    "TaxesPayableCurrent",
    "SalesAndExciseTaxPayableCurrent",
    "ContractWithCustomerLiabilityCurrent",
    "ContractWithCustomerRefundLiabilityCurrent",
    "OperatingLeaseLiabilityCurrent",
    "DeferredRevenueCurrent",
    "DeferredIncomeCurrent",
    "DividendsPayableCurrent",
    "InterestPayableCurrent",
    "InterestAndDividendsPayableCurrent",
    "DerivativeLiabilitiesCurrent",
    "WarrantLiabilityCurrent",
    "AccruedMarketingCostsCurrent",
    "AccruedAdvertisingCurrent",
    "AccruedProfessionalFeesCurrent",
    "AccruedRoyaltiesCurrent",
    "AccruedInsuranceCurrent",
    "SelfInsuranceReserveCurrent",
    "RegulatoryLiabilityCurrent",
    "AccruedEnvironmentalLossContingenciesCurrent",
    "LossContingencyAccrualCarryingValueCurrent",
    "SettlementLiabilitiesCurrent",
    "BusinessCombinationContingentConsiderationLiabilityCurrent",
    "RestructuringReserveCurrent",
    "ProductWarrantyAccrualClassifiedCurrent",
    "LiabilitiesOfDisposalGroupIncludingDiscontinuedOperationCurrent",
    "AssetRetirementObligationsCurrent",
    "DepositLiabilityCurrent",
}


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    if ":" in tag:
        return tag.split(":", 1)[1]
    return tag


def _concept_from_href(href: str) -> str:
    frag = href.split("#", 1)[-1]
    if "_" in frag:
        return frag.split("_", 1)[1]
    return frag


def _normalize_role(role: str) -> str:
    return (role or "").strip()


@dataclass
class StatementFact:
    concept: str
    namespace: str
    value: Decimal
    unit: str
    decimals: str
    start_date: str | None
    end_date: str
    context_ref: str
    is_dimensioned: bool = False


@dataclass
class FilingStatementBundle:
    cik: str
    accession: str
    source_dir_url: str
    bs_roles: list[str] = field(default_factory=list)
    cf_roles: list[str] = field(default_factory=list)
    role_names: dict[str, str] = field(default_factory=dict)
    pre_arcs: dict[str, list[tuple[str, str, float, str]]] = field(default_factory=dict)
    cal_arcs: dict[str, dict[str, list[tuple[str, float, float]]]] = field(default_factory=dict)
    labels: dict[str, dict[str, str]] = field(default_factory=dict)
    facts: list[StatementFact] = field(default_factory=list)
    instance_file: str = ""
    fetch_error: str = ""


def _parse_filing_summary(xml_bytes: bytes) -> tuple[list[str], list[str], dict[str, str]]:
    bs_roles: list[str] = []
    cf_roles: list[str] = []
    role_names: dict[str, str] = {}
    root = ET.fromstring(xml_bytes)
    for rep in root.findall(".//Report"):
        cat = (rep.findtext("MenuCategory") or "").strip()
        short = (rep.findtext("ShortName") or "").strip()
        long_n = (rep.findtext("LongName") or "").strip()
        role = _normalize_role(rep.findtext("Role") or "")
        if not role:
            continue
        role_names[role] = short or long_n
        if cat and cat.lower() != "statements":
            continue
        sl = short.lower()
        if "parenthetical" in sl:
            continue
        if any(k in sl for k in ("balance sheet", "financial position", "statements of condition")):
            if role not in bs_roles:
                bs_roles.append(role)
        elif "cash flow" in sl:
            if role not in cf_roles:
                cf_roles.append(role)
    return bs_roles, cf_roles, role_names


def _parse_labels(xml_bytes: bytes) -> dict[str, dict[str, str]]:
    labels: dict[str, dict[str, str]] = {}
    root = ET.fromstring(xml_bytes)
    for link in root.iter():
        if _local_name(link.tag) != "labelLink":
            continue
        locs: dict[str, str] = {}
        lbls: dict[str, tuple[str, str]] = {}
        arcs: list[tuple[str, str]] = []
        for child in link:
            ln = _local_name(child.tag)
            if ln == "loc":
                lbl = child.attrib.get("{http://www.w3.org/1999/xlink}label", "")
                href = child.attrib.get("{http://www.w3.org/1999/xlink}href", "")
                if lbl and href:
                    locs[lbl] = _concept_from_href(href)
            elif ln == "label":
                lbl = child.attrib.get("{http://www.w3.org/1999/xlink}label", "")
                role = child.attrib.get("{http://www.w3.org/1999/xlink}role", "")
                role_name = role.rsplit("/", 1)[-1] if role else "label"
                txt = (child.text or "").strip()
                if lbl and txt:
                    lbls[lbl] = (role_name, txt)
            elif ln == "labelArc":
                frm = child.attrib.get("{http://www.w3.org/1999/xlink}from", "")
                to = child.attrib.get("{http://www.w3.org/1999/xlink}to", "")
                if frm and to:
                    arcs.append((frm, to))
        for frm, to in arcs:
            concept = locs.get(frm)
            lbl_info = lbls.get(to)
            if concept and lbl_info:
                labels.setdefault(concept, {})[lbl_info[0]] = lbl_info[1]
    return labels


def _parse_pre_linkbase(xml_bytes: bytes) -> dict[str, list[tuple[str, str, float, str]]]:
    out: dict[str, list[tuple[str, str, float, str]]] = {}
    root = ET.fromstring(xml_bytes)
    for link in root.iter():
        if _local_name(link.tag) != "presentationLink":
            continue
        role = _normalize_role(link.attrib.get("{http://www.w3.org/1999/xlink}role", ""))
        locs: dict[str, str] = {}
        arcs: list[tuple[str, str, float, str]] = []
        for child in link:
            ln = _local_name(child.tag)
            if ln == "loc":
                lbl = child.attrib.get("{http://www.w3.org/1999/xlink}label", "")
                href = child.attrib.get("{http://www.w3.org/1999/xlink}href", "")
                if lbl and href:
                    locs[lbl] = _concept_from_href(href)
            elif ln == "presentationArc":
                frm = child.attrib.get("{http://www.w3.org/1999/xlink}from", "")
                to = child.attrib.get("{http://www.w3.org/1999/xlink}to", "")
                order = float(child.attrib.get("order", "0") or 0)
                pref = child.attrib.get("preferredLabel", "").rsplit("/", 1)[-1]
                if frm and to:
                    arcs.append((frm, to, order, pref))
        if role:
            resolved = [(locs[f], locs[t], o, p) for f, t, o, p in arcs if f in locs and t in locs]
            resolved.sort(key=lambda x: x[2])
            out.setdefault(role, []).extend(resolved)
    return out


def _parse_cal_linkbase(xml_bytes: bytes) -> dict[str, dict[str, list[tuple[str, float, float]]]]:
    out: dict[str, dict[str, list[tuple[str, float, float]]]] = {}
    root = ET.fromstring(xml_bytes)
    for link in root.iter():
        if _local_name(link.tag) != "calculationLink":
            continue
        role = _normalize_role(link.attrib.get("{http://www.w3.org/1999/xlink}role", ""))
        locs: dict[str, str] = {}
        arcs: list[tuple[str, str, float, float]] = []
        for child in link:
            ln = _local_name(child.tag)
            if ln == "loc":
                lbl = child.attrib.get("{http://www.w3.org/1999/xlink}label", "")
                href = child.attrib.get("{http://www.w3.org/1999/xlink}href", "")
                if lbl and href:
                    locs[lbl] = _concept_from_href(href)
            elif ln == "calculationArc":
                frm = child.attrib.get("{http://www.w3.org/1999/xlink}from", "")
                to = child.attrib.get("{http://www.w3.org/1999/xlink}to", "")
                weight = float(child.attrib.get("weight", "1") or 1)
                order = float(child.attrib.get("order", "0") or 0)
                if frm and to:
                    arcs.append((frm, to, weight, order))
        if role:
            tree = out.setdefault(role, {})
            for f, t, w, o in sorted(arcs, key=lambda x: x[3]):
                if f in locs and t in locs:
                    tree.setdefault(locs[f], []).append((locs[t], w, o))
    return out


def _parse_instance_xml(xml_bytes: bytes) -> list[StatementFact]:
    root = ET.fromstring(xml_bytes)
    contexts: dict[str, tuple[str | None, str, bool]] = {}
    units: dict[str, str] = {}
    facts: list[StatementFact] = []

    for elem in root:
        ln = _local_name(elem.tag)
        if ln == "context":
            cid = elem.attrib.get("id", "")
            has_dim = any(_local_name(sub.tag) in ("explicitMember", "typedMember") for sub in elem.iter())
            period_el = next((sub for sub in elem if _local_name(sub.tag) == "period"), None)
            if cid and period_el is not None:
                inst = next((sub.text.strip() for sub in period_el if _local_name(sub.tag) == "instant" and sub.text), None)
                if inst:
                    contexts[cid] = (None, inst, has_dim)
                else:
                    st = next((sub.text.strip() for sub in period_el if _local_name(sub.tag) == "startDate" and sub.text), None)
                    en = next((sub.text.strip() for sub in period_el if _local_name(sub.tag) == "endDate" and sub.text), None)
                    if en:
                        contexts[cid] = (st, en, has_dim)
        elif ln == "unit":
            uid = elem.attrib.get("id", "")
            meas = next((sub.text.strip() for sub in elem.iter() if _local_name(sub.tag) == "measure" and sub.text), "")
            if uid and meas:
                units[uid] = meas.split(":")[-1]

    for elem in root:
        cid = elem.attrib.get("contextRef")
        uid = elem.attrib.get("unitRef")
        if not cid or not uid or cid not in contexts:
            continue
        unit = units.get(uid, "")
        if unit.upper() != "USD":
            continue
        raw_txt = (elem.text or "").strip()
        if not raw_txt:
            continue
        try:
            val = Decimal(raw_txt)
        except Exception:
            continue
        ns_uri = elem.tag.split("}", 1)[0][1:] if "}" in elem.tag else ""
        ns = "us-gaap" if "us-gaap" in ns_uri else ("dei" if "dei" in ns_uri else "custom")
        if ns == "dei":
            continue
        st, en, is_dim = contexts[cid]
        facts.append(
            StatementFact(
                concept=_local_name(elem.tag),
                namespace=ns,
                value=val,
                unit=unit,
                decimals=elem.attrib.get("decimals", ""),
                start_date=st,
                end_date=en,
                context_ref=cid,
                is_dimensioned=is_dim,
            )
        )
    return facts


def fetch_filing_statement_bundle(
    cik: str,
    accession: str,
    *,
    user_agent: str,
    cache_dir: Path = sec_client.DEFAULT_CACHE_DIR,
    stats: dict[str, int] | None = None,
) -> FilingStatementBundle:
    """Download (once, cached) and parse FilingSummary, _pre, _cal, _lab, and XBRL instance for one accession."""
    cik_num = str(int(cik))
    acc_nodash = accession.replace("-", "")
    base_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nodash}"
    bundle = FilingStatementBundle(cik=cik.zfill(10), accession=accession, source_dir_url=base_url)

    try:
        idx_raw, _ = sec_client.fetch_cached(f"{base_url}/index.json", user_agent=user_agent, cache_dir=cache_dir, stats=stats)
        items = [it["name"] for it in json.loads(idx_raw.decode("utf-8")).get("directory", {}).get("item", [])]
    except Exception as exc:
        bundle.fetch_error = f"index.json fetch failed: {exc}"
        return bundle

    if "FilingSummary.xml" in items:
        try:
            fs_raw, _ = sec_client.fetch_cached(f"{base_url}/FilingSummary.xml", user_agent=user_agent, cache_dir=cache_dir, stats=stats)
            bundle.bs_roles, bundle.cf_roles, bundle.role_names = _parse_filing_summary(fs_raw)
        except Exception:
            pass

    pre_name = next((n for n in items if n.endswith("_pre.xml")), None)
    cal_name = next((n for n in items if n.endswith("_cal.xml")), None)
    lab_name = next((n for n in items if n.endswith("_lab.xml")), None)
    inst_name = next((n for n in items if n.endswith("_htm.xml")), None)
    if not inst_name:
        inst_name = next(
            (
                n for n in items
                if n.endswith(".xml")
                and not n.startswith("R")
                and n not in ("FilingSummary.xml", "MetaLinks.xml")
                and not any(s in n for s in ("_cal", "_def", "_lab", "_pre"))
            ),
            None,
        )
    bundle.instance_file = inst_name or ""

    if pre_name:
        try:
            raw, _ = sec_client.fetch_cached(f"{base_url}/{pre_name}", user_agent=user_agent, cache_dir=cache_dir, stats=stats)
            bundle.pre_arcs = _parse_pre_linkbase(raw)
        except Exception:
            pass
    if cal_name:
        try:
            raw, _ = sec_client.fetch_cached(f"{base_url}/{cal_name}", user_agent=user_agent, cache_dir=cache_dir, stats=stats)
            bundle.cal_arcs = _parse_cal_linkbase(raw)
        except Exception:
            pass
    if lab_name:
        try:
            raw, _ = sec_client.fetch_cached(f"{base_url}/{lab_name}", user_agent=user_agent, cache_dir=cache_dir, stats=stats)
            bundle.labels = _parse_labels(raw)
        except Exception:
            pass
    if inst_name:
        try:
            raw, _ = sec_client.fetch_cached(f"{base_url}/{inst_name}", user_agent=user_agent, cache_dir=cache_dir, stats=stats)
            bundle.facts = _parse_instance_xml(raw)
        except Exception as exc:
            bundle.fetch_error = f"instance parse failed: {exc}"

    return bundle


def _classify_liability_concept(concept: str, labels: dict[str, dict[str, str]]) -> str:
    """Return 'debt', 'non_debt', or 'ambiguous' for a direct child of LiabilitiesCurrent."""
    if concept in DEBT_TAGS_EXACT:
        return "debt"
    if concept in NON_DEBT_TAGS_EXACT:
        return "non_debt"

    lbl_map = labels.get(concept, {})
    lbl = (lbl_map.get("terseLabel") or lbl_map.get("label") or "").lower()
    cl = concept.lower()

    # Never treat operating leases, assets, or taxes/payables as debt
    if any(k in cl or k in lbl for k in (
        "operating lease", "operatinglease", "accounts payable", "accountspayable",
        "accrued", "deferred", "contract with customer", "tax", "dividend",
        "interest payable", "interestpayable", "derivative", "warrant",
        "disposal group", "asset retirement", "insurance", "warranty",
        "restructuring", "deposit", "regulatory", "compensation", "employee",
        "payroll", "royalt", "rebate", "receivable", "asset", "held for sale",
    )):
        # Guard against combined labels like "accrued liabilities and short-term debt"
        if any(dk in lbl for dk in ("debt", "borrowing", "commercial paper", "notes payable", "credit facilit")):
            return "ambiguous"
        return "non_debt"

    if any(k in lbl for k in (
        "short-term debt", "short term debt", "short-term borrowing", "short term borrowing",
        "current portion of long-term debt", "current maturities of long-term debt",
        "long-term debt, current", "commercial paper", "notes payable", "lines of credit",
        "credit facility", "borrowings", "debt due within", "current debt",
    )) and not any(bad in lbl for bad in ("noncurrent", "long-term portion", "excluding current", "operating lease")):
        return "debt"

    return "ambiguous"


def _instant_facts_map(bundle: FilingStatementBundle, period_end: str) -> dict[str, list[StatementFact]]:
    out: dict[str, list[StatementFact]] = {}
    for f in bundle.facts:
        if not f.is_dimensioned and f.start_date is None and f.end_date == period_end:
            out.setdefault(f.concept, []).append(f)
    return out


def _ytd_facts_map(bundle: FilingStatementBundle, period_end: str) -> dict[str, list[StatementFact]]:
    out: dict[str, list[StatementFact]] = {}
    for f in bundle.facts:
        if not f.is_dimensioned and f.start_date is not None and f.end_date == period_end:
            out.setdefault(f.concept, []).append(f)
    return out


def verify_current_debt_from_statement(
    bundle: FilingStatementBundle,
    *,
    period_end: str,
    sector_profile: str,
) -> dict[str, Any]:
    """Verify current_debt_usd_m using authoritative presentation & calculation hierarchies."""
    if bundle.fetch_error or not bundle.facts:
        return {"status": "unresolved", "reason": bundle.fetch_error or "no_instance_facts"}

    inst = _instant_facts_map(bundle, period_end)
    bs_roles = bundle.bs_roles or [
        r for r in bundle.cal_arcs if "balance" in (bundle.role_names.get(r, "").lower() + r.lower())
    ]

    # Route 1: Direct DebtCurrent (or DebtCurrent calculation subtree) on Consolidated Balance Sheet
    for role in bs_roles:
        pre_tags = {c for p, c, _, _ in bundle.pre_arcs.get(role, [])} | {p for p, c, _, _ in bundle.pre_arcs.get(role, [])}
        for total_tag in ("DebtCurrent",):
            if total_tag in pre_tags and total_tag in inst and len({f.value for f in inst[total_tag]}) == 1:
                val = inst[total_tag][0].value
                if val >= 0:
                    return {
                        "status": "verified",
                        "rule_id": "CD-STMT-DIRECT-001",
                        "value_usd_m": val / USD_MILLION,
                        "basis": "statement_consolidated_current_debt",
                        "tags": [total_tag],
                        "role": role,
                        "breakdown": f"{total_tag} = {val / USD_MILLION} USD_M (BS role {bundle.role_names.get(role, role)})",
                    }

    # Route 2: Exact Calculation Linkbase (_cal.xml) decomposition of LiabilitiesCurrent
    for role in bs_roles:
        cal_tree = bundle.cal_arcs.get(role, {})
        children = cal_tree.get("LiabilitiesCurrent")
        if not children or "LiabilitiesCurrent" not in inst:
            continue
        liab_vals = {f.value for f in inst["LiabilitiesCurrent"]}
        if len(liab_vals) != 1:
            continue
        liab_cur = next(iter(liab_vals))
        tol = Decimal("1000000") if any(f.decimals == "-6" for f in inst["LiabilitiesCurrent"]) else Decimal("1")

        calc_sum = Decimal(0)
        missing_child = False
        debt_parts: list[tuple[str, Decimal]] = []
        non_debt_parts: list[tuple[str, Decimal]] = []
        ambiguous_parts: list[str] = []

        for child_tag, weight, _ in children:
            c_facts = inst.get(child_tag, [])
            c_vals = {f.value for f in c_facts}
            if len(c_vals) != 1:
                missing_child = True
                break
            c_val = next(iter(c_vals)) * Decimal(str(weight))
            calc_sum += c_val
            if c_val == 0:
                continue
            cls = _classify_liability_concept(child_tag, bundle.labels)
            if cls == "debt":
                debt_parts.append((child_tag, c_val))
            elif cls == "non_debt":
                non_debt_parts.append((child_tag, c_val))
            else:
                ambiguous_parts.append(child_tag)

        if not missing_child and not ambiguous_parts and abs(calc_sum - liab_cur) <= tol:
            debt_total = sum((v for _, v in debt_parts), Decimal(0))
            if debt_total >= 0:
                tags_used = [t for t, _ in debt_parts] or ["LiabilitiesCurrent"]
                bd_items = [f"{t}={v / USD_MILLION}M" for t, v in debt_parts]
                return {
                    "status": "verified",
                    "rule_id": "CD-STMT-CAL-001",
                    "value_usd_m": debt_total / USD_MILLION,
                    "basis": "statement_cal_reconciled_current_debt",
                    "tags": tags_used,
                    "role": role,
                    "breakdown": (
                        f"LiabilitiesCurrent ({liab_cur / USD_MILLION}M) = "
                        f"debt ({', '.join(bd_items) if bd_items else '0M'}) + "
                        f"non_debt ({sum((v for _, v in non_debt_parts), Decimal(0)) / USD_MILLION}M)"
                    ),
                }

    # Route 3: Direct current-debt line on Balance Sheet presentation when LiabilitiesCurrent is absent or incomplete
    # Only accept when the BS role explicitly presents a single unambiguous current-debt line item (not LongTermDebt total)
    for role in bs_roles:
        pre_items = bundle.pre_arcs.get(role, [])
        bs_tags = [c for _, c, _, _ in pre_items]
        present_debt_lines: list[tuple[str, Decimal]] = []
        for tag in bs_tags:
            if tag in DEBT_TAGS_EXACT and tag in inst and len({f.value for f in inst[tag]}) == 1:
                lbl = (bundle.labels.get(tag, {}).get("terseLabel") or bundle.labels.get(tag, {}).get("label") or "").lower()
                if "operating lease" in lbl or tag in ("OperatingLeaseLiabilityCurrent",):
                    continue
                val = inst[tag][0].value
                if val >= 0:
                    present_debt_lines.append((tag, val))
        # Deduplicate tags preserving order
        seen = set()
        uniq_lines = []
        for t, v in present_debt_lines:
            if t not in seen:
                seen.add(t)
                uniq_lines.append((t, v))
        if len(uniq_lines) == 1:
            t, v = uniq_lines[0]
            if t in (
                "LongTermDebtCurrent",
                "LongTermDebtAndCapitalLeaseObligationsCurrent",
                "LongTermDebtAndFinanceLeasesCurrent",
                "ShortTermBorrowings",
                "NotesPayableCurrent",
            ):
                # Ensure no other current-debt sibling tags exist in instance XML for this filing
                other_inst_debt = [
                    ot for ot in DEBT_TAGS_EXACT
                    if ot != t and ot in inst and any(f.value > 0 for f in inst[ot])
                ]
                if not other_inst_debt:
                    return {
                        "status": "verified",
                        "rule_id": "CD-STMT-BS-001",
                        "value_usd_m": v / USD_MILLION,
                        "basis": "statement_single_current_debt_line",
                        "tags": [t],
                        "role": role,
                        "breakdown": f"{t} = {v / USD_MILLION} USD_M (single current-debt line on BS {bundle.role_names.get(role, role)})",
                    }

    return {"status": "unresolved", "reason": "statement_hierarchy_unresolved"}


def verify_capex_from_statement(
    bundle: FilingStatementBundle,
    *,
    period_end: str,
    sector_profile: str,
) -> dict[str, Any]:
    """Verify capex_ytd_usd_m using Cash Flow Statement hierarchy while preserving PP&E definition."""
    if bundle.fetch_error or not bundle.facts:
        return {"status": "unresolved", "reason": bundle.fetch_error or "no_instance_facts"}

    ytd = _ytd_facts_map(bundle, period_end)
    cf_roles = bundle.cf_roles or [
        r for r in bundle.pre_arcs if "cash" in (bundle.role_names.get(r, "").lower() + r.lower())
    ]

    for role in cf_roles:
        cf_tags = {c for _, c, _, _ in bundle.pre_arcs.get(role, [])}
        for tag in ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"):
            if tag in cf_tags and tag in ytd:
                # Pick YTD cumulative (longest duration ending on period_end)
                longest = max(ytd[tag], key=lambda f: (f.end_date, "" if not f.start_date else f.start_date), default=None)
                # Actually longest duration = earliest start_date!
                longest = min(ytd[tag], key=lambda f: f.start_date or "9999-99-99")
                if longest.value >= 0:
                    return {
                        "status": "verified",
                        "rule_id": "CAPEX-STMT-PPE-001",
                        "value_usd_m": longest.value / USD_MILLION,
                        "basis": "statement_cf_ppe_capex",
                        "tags": [tag],
                        "role": role,
                        "breakdown": f"{tag} = {longest.value / USD_MILLION} USD_M (CF role {bundle.role_names.get(role, role)})",
                    }

        # Bundled / real-estate acquisition -> partial finding only, never official PP&E CapEx
        for bundled_tag in (
            "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets",
            "PaymentsToAcquireRealEstate",
        ):
            if bundled_tag in cf_tags and bundled_tag in ytd:
                longest = min(ytd[bundled_tag], key=lambda f: f.start_date or "9999-99-99")
                if longest.value >= 0:
                    return {
                        "status": "partial_resolution",
                        "rule_id": "CAPEX-STMT-PARTIAL-001",
                        "alternative_value_usd_m": longest.value / USD_MILLION,
                        "basis": "bundled_capex_partial",
                        "tags": [bundled_tag],
                        "role": role,
                        "breakdown": f"{bundled_tag} = {longest.value / USD_MILLION} USD_M (bundled with intangibles/real estate)",
                    }

    return {"status": "unresolved", "reason": "statement_cf_capex_unresolved"}
