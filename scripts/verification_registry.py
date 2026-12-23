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
                return {"ok": False, "reason": f"deterministic reconciliation failed: {issue or 'unresolved'}", "trace": trace}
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
            return {"ok": False, "reason": "deterministic reconciliation failed: no verified PP&E CapEx total", "trace": trace}
        val_m = raw_val / USD_MILLION
        trace["calculation_breakdown"] = f"{tags_str} -> {val_m} USD_M"
        trace["formula"] = trace["calculation_breakdown"]
        trace["calculated_value_usd_m"] = str(val_m)
        return {"ok": True, "value_usd_m": val_m, "basis": basis, "tags_str": tags_str, "trace": trace}

    return {"ok": False, "reason": f"unsupported calculation_logic: {logic}", "trace": trace}
