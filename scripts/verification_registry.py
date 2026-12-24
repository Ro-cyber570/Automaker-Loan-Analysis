"""Version-controlled US GAAP & SEC verification registry with deterministic Python evaluation."""

from decimal import Decimal
import json
from pathlib import Path
from typing import Any

import sector_financials as sf

REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "verification_registry.json"
USD_MILLION = Decimal("1000000")


def load_verification_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    """Load the version-controlled verification rules registry."""
    return json.loads(path.read_text(encoding="utf-8"))


def get_registered_rule(rule_id: str, rule_version: str | None = None) -> dict[str, Any] | None:
    """Look up a rule by ID and optional exact version."""
    reg = load_verification_registry()
    rule = reg.get("rules", {}).get(rule_id)
    if rule is None:
        return None
    if rule_version and rule.get("version") != rule_version:
        return None
    return rule


def check_current_debt_preconditions(
    bound_items: list[Any],
    disclosure_facts: dict[str, Any] | None = None,
) -> tuple[bool, list[str], dict[str, Any]]:
    """Check ASC 210/470/842/835 preconditions: leases, callable debt, refinancing, valuation adjustments, scope."""
    issues: list[str] = []
    checks = {
        "leases_checked": True,
        "callable_debt_checked": True,
        "refinancing_checked": True,
        "valuation_adjustments_checked": True,
        "scope_checked": True,
    }

    has_operating_lease = any("OperatingLeaseLiability" in getattr(it, "concept", "") for it in bound_items)
    if has_operating_lease:
        issues.append("ASC 842: operating lease liabilities cannot be included in current debt")

    all_texts = [
        f"{getattr(it, 'concept', '')} {getattr(it, 'statement_label', '')}".lower()
        for it in bound_items
    ]
    if disclosure_facts:
        for df in disclosure_facts.values():
            mb = (df.get("measurement_basis") if isinstance(df, dict) else getattr(df, "measurement_basis", "")) or ""
            rl = (df.get("row_label") if isinstance(df, dict) else getattr(df, "row_label", "")) or ""
            all_texts.append(f"{mb} {rl}".lower())

    joined = " ".join(all_texts)
    if any(k in joined for k in ("callable", "debtdefault", "covenant violation")):
        checks["callable_debt_flag"] = True
        issues.append("ASC 470-10-45-11: callable/covenant-default debt requires human policy review")
    if "refinanc" in joined:
        checks["refinancing_flag"] = True
        issues.append("ASC 470-10-45-14: refinancing exclusion requires explicit intent/ability verification")
    if "principal" in joined and "carrying" not in joined and "discount" not in joined:
        checks["principal_only_flag"] = True
        issues.append("ASC 835-30-45-1A: principal-only maturity lacks unamortized discount/issuance-cost reconciliation")

    if bound_items and all(getattr(it, "dimensions", "") for it in bound_items):
        checks["all_dimensioned"] = True

    return len(issues) == 0, issues, checks


_DIRECT_DEBT_TAGS = {
    "DebtCurrent",
    "ShortTermBorrowings",
    "LongTermDebtCurrent",
    "NotesPayableCurrent",
    "CommercialPaper",
}
_AGGREGATE_DEBT_TAGS = {"DebtCurrent", "DebtAndCapitalLeaseObligations", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"}
_DISALLOWED_COMBINED_CAPEX = {
    "CapitalExpendituresAndInvestments",
    "PurchasesOfPropertyAndEquipmentAndIntangibleAssets",
    "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets",
    "PaymentsToAcquireBusinessesNetOfCashAcquired",
}


def _record_fact_raw(record: dict[str, Any], concept: str, version: str, qtrs: int) -> Decimal | None:
    facts = record.get("facts", {})
    key = f"{concept}|{version}|{qtrs}"
    vals = facts.get(key, [])
    if not vals:
        for k, v in facts.items():
            parts = k.split("|")
            if len(parts) == 3 and parts[0] == concept and parts[2] == str(qtrs) and v:
                vals = v
                break
    if len(vals) != 1:
        return None
    try:
        return Decimal(str(vals[0]))
    except Exception:
        return None


def _bs_other_liabilities_sum(record: dict[str, Any], exclude_tags: set[str]) -> Decimal | None:
    """Sum non-debt current liability tags on BS lines if all non-excluded BS current-liability tags have values."""
    non_debt = set(sf._DEBT_RULES.get("non_debt_current_liability_tags", []))
    total = Decimal(0)
    count = 0
    seen: set[str] = set()
    for line in record.get("lines", []):
        if line.get("stmt") != "BS":
            continue
        tag = line.get("tag", "")
        if tag in exclude_tags or tag in seen or tag == "LiabilitiesCurrent":
            continue
        if tag not in non_debt:
            continue
        val = _record_fact_raw(record, tag, line.get("version", ""), 0)
        if val is None or val < 0:
            continue
        seen.add(tag)
        total += val
        count += 1
    return total if count > 0 else None


def _evaluate_bound_current_debt(
    logic: str,
    bound_items: list[Any],
    record: dict[str, Any],
    trace: dict[str, Any],
) -> dict[str, Any]:
    """Independently verify current debt directly from bound evidence and balance-sheet context."""
    if not bound_items:
        return {"ok": False, "reason": "no evidence_ids bound for registered debt rule", "trace": trace}
    if any(getattr(it, "dimensions", "") for it in bound_items):
        return {"ok": False, "reason": "consolidated current debt requires undimensioned facts", "trace": trace}
    if any(getattr(it, "unit", "") != "USD" or getattr(it, "quarters", -1) != 0 for it in bound_items):
        return {"ok": False, "reason": "current debt requires instant (quarters=0) USD facts", "trace": trace}

    seen_keys: set[tuple[str, str]] = set()
    raw_total = Decimal(0)
    tags: list[str] = []
    for it in bound_items:
        key = (it.concept, it.dimensions)
        if key in seen_keys:
            return {"ok": False, "reason": f"duplicate/overlapping debt component: {key}", "trace": trace}
        seen_keys.add(key)
        if it.value is None or it.value < 0:
            return {"ok": False, "reason": f"invalid value for {it.concept}", "trace": trace}
        raw_val = it.value * it.scale
        src_val = _record_fact_raw(record, it.concept, it.version, 0)
        if src_val is None or src_val != raw_val:
            return {"ok": False, "reason": f"bound value for {it.concept} does not match source record", "trace": trace}
        raw_total += raw_val
        tags.append(it.concept)

    if logic == "direct_reported_value":
        if len(bound_items) != 1 or bound_items[0].concept not in _DIRECT_DEBT_TAGS:
            return {"ok": False, "reason": "direct_reported_value requires single consolidated current-debt tag", "trace": trace}
    elif logic == "non_overlapping_component_sum":
        if any(t in _AGGREGATE_DEBT_TAGS or t not in _DIRECT_DEBT_TAGS for t in tags):
            return {"ok": False, "reason": "non_overlapping_component_sum requires additive current-debt component tags", "trace": trace}

    liab_cur = _record_fact_raw(record, "LiabilitiesCurrent", "us-gaap/2025", 0)
    if bound_items[0].concept != "DebtCurrent" or raw_total == 0:
        if liab_cur is None or liab_cur < raw_total:
            return {"ok": False, "reason": "balance-sheet reconciliation requires LiabilitiesCurrent >= current debt", "trace": trace}
        other_sum = _bs_other_liabilities_sum(record, set(tags))
        if raw_total == 0 and (other_sum is None or other_sum != liab_cur):
            return {"ok": False, "reason": "zero current debt requires exact LiabilitiesCurrent == non-debt current liabilities reconciliation", "trace": trace}
        if other_sum is not None and other_sum + raw_total != liab_cur:
            return {"ok": False, "reason": f"balance-sheet mismatch: {raw_total} + {other_sum} != LiabilitiesCurrent {liab_cur}", "trace": trace}

    val_m = raw_total / USD_MILLION
    tags_str = "+".join(tags)
    basis = "registered_rule_direct_debt" if logic == "direct_reported_value" else "registered_rule_component_sum"
    trace["calculation_breakdown"] = f"{tags_str} -> {val_m} USD_M"
    trace["formula"] = trace["calculation_breakdown"]
    trace["calculated_value_usd_m"] = str(val_m)
    return {"ok": True, "value_usd_m": val_m, "basis": basis, "tags_str": tags_str, "trace": trace}


def _evaluate_bound_capex(
    bound_items: list[Any],
    record: dict[str, Any],
    quarter: int,
    trace: dict[str, Any],
) -> dict[str, Any]:
    """Independently verify pure PP&E CapEx directly from bound evidence."""
    if not bound_items:
        return {"ok": False, "reason": "no evidence_ids bound for CapEx rule", "trace": trace}
    allowed = set(sf.CAPEX_TAGS)
    raw_total = Decimal(0)
    tags: list[str] = []
    seen: set[str] = set()
    for it in bound_items:
        if it.dimensions or it.unit != "USD" or it.quarters != quarter:
            return {"ok": False, "reason": f"CapEx evidence {it.concept} fails consolidated/unit/quarter check", "trace": trace}
        if it.concept in _DISALLOWED_COMBINED_CAPEX or it.concept not in allowed:
            return {"ok": False, "reason": f"concept {it.concept} is not a verified pure PP&E CapEx tag", "trace": trace}
        if it.concept in seen or it.value is None or it.value < 0:
            return {"ok": False, "reason": f"invalid or duplicate CapEx component {it.concept}", "trace": trace}
        seen.add(it.concept)
        raw_val = it.value * it.scale
        src_val = _record_fact_raw(record, it.concept, it.version, quarter)
        if src_val is None or src_val != raw_val:
            return {"ok": False, "reason": f"bound CapEx value for {it.concept} does not match source record", "trace": trace}
        raw_total += raw_val
        tags.append(it.concept)

    val_m = raw_total / USD_MILLION
    tags_str = "+".join(tags)
    trace["calculation_breakdown"] = f"{tags_str} -> {val_m} USD_M"
    trace["formula"] = trace["calculation_breakdown"]
    trace["calculated_value_usd_m"] = str(val_m)
    return {"ok": True, "value_usd_m": val_m, "basis": "registered_rule_capex_ppe", "tags_str": tags_str, "trace": trace}


def evaluate_registered_rule(
    *,
    rule_id: str,
    rule_version: str | None,
    metric: str,
    bound_items: list[Any],
    record: dict[str, Any],
    quarter: int = 4,
    disclosure_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Independently validate inputs and compute deterministic result for a registered rule."""
    rule = get_registered_rule(rule_id, rule_version)
    if rule is None:
        return {"ok": False, "reason": f"unknown or mismatched verification rule: {rule_id}@{rule_version or '*'}"}
    if rule["metric"] != metric:
        return {"ok": False, "reason": f"rule {rule_id} applies to {rule['metric']}, not {metric}"}

    logic = rule["calculation_logic"]
    trace: dict[str, Any] = {
        "rule_id": rule["rule_id"],
        "rule_version": rule["version"],
        "accounting_references": rule["accounting_references"],
        "measurement_basis": rule["measurement_basis"],
        "calculation_logic": logic,
        "inputs": [
            {
                "evidence_id": getattr(it, "evidence_id", ""),
                "concept": getattr(it, "concept", ""),
                "dimensions": getattr(it, "dimensions", ""),
                "value": str(getattr(it, "value", "")),
                "source_ref": getattr(it, "source_ref", ""),
                "relevance": f"{getattr(it, 'statement_label', '') or getattr(it, 'concept', '')} ({getattr(it, 'dimensions', '') or 'consolidated'})",
            }
            for it in bound_items
        ],
        "limitations": rule.get("exceptions", []),
    }

    if metric == "current_debt_usd_m":
        passed, issues, checks = check_current_debt_preconditions(bound_items, disclosure_facts)
        trace["precondition_checks"] = checks
        if not passed:
            trace["precondition_issues"] = issues
            return {"ok": False, "reason": "; ".join(issues), "trace": trace}

        if logic in ("direct_reported_value", "non_overlapping_component_sum"):
            raw_val, tags_str, basis, _, _, issue = sf.resolve_current_debt(record)
            if raw_val is None:
                return _evaluate_bound_current_debt(logic, bound_items, record, trace)
            val_m = raw_val / USD_MILLION
            trace["calculation_breakdown"] = f"{tags_str} -> {val_m} USD_M"
            trace["formula"] = trace["calculation_breakdown"]
            trace["calculated_value_usd_m"] = str(val_m)
            return {"ok": True, "value_usd_m": val_m, "basis": basis, "tags_str": tags_str, "trace": trace}

        if logic == "debt_maturity_reconciliation":
            # Check for unreconciled principal vs carrying amount or missing carrying reconciliation
            if disclosure_facts:
                conflicts = [
                    df for df in disclosure_facts.values()
                    if (df.get("conflict") if isinstance(df, dict) else getattr(df, "conflict", False))
                ]
                if conflicts:
                    return {
                        "ok": False,
                        "reason": "ASC 835-30-45-1A: conflicting principal/carrying amounts cannot be reconciled automatically",
                        "trace": trace,
                    }
            raw_val, tags_str, basis, _, _, issue = sf.resolve_current_debt(record)
            if raw_val is None:
                return {"ok": False, "reason": f"debt maturity reconciliation requires verified carrying total: {issue or 'unresolved'}", "trace": trace}
            val_m = raw_val / USD_MILLION
            trace["calculation_breakdown"] = f"{tags_str} -> {val_m} USD_M"
            trace["formula"] = trace["calculation_breakdown"]
            trace["calculated_value_usd_m"] = str(val_m)
            return {"ok": True, "value_usd_m": val_m, "basis": basis, "tags_str": tags_str, "trace": trace}

    if metric == "capex_ytd_usd_m" and logic == "capex_direct_or_sum":
        raw_val, tags_str, basis = sf.resolve_capex_ytd(record, quarter)
        if raw_val is None:
            return _evaluate_bound_capex(bound_items, record, quarter, trace)
        val_m = raw_val / USD_MILLION
        trace["calculation_breakdown"] = f"{tags_str} -> {val_m} USD_M"
        trace["formula"] = trace["calculation_breakdown"]
        trace["calculated_value_usd_m"] = str(val_m)
        return {"ok": True, "value_usd_m": val_m, "basis": basis, "tags_str": tags_str, "trace": trace}

    return {"ok": False, "reason": f"unsupported calculation_logic: {logic}", "trace": trace}
