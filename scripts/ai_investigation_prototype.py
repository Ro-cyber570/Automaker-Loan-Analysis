"""Minimal AI investigation prototype with trusted SEC evidence construction and deterministic gating.

Scope: Inherits `sector_financials.read_quarter` extraction boundaries — USD-only (`uom == "USD"`,
`scale == 1`), parent-registrant consolidated data (`coreg == ""`), primary statements (`IS`/`BS`/`CF`,
`inpth == "0"`), and exact period-end facts (`ddate == period`).
"""

from decimal import Decimal
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from pydantic import BaseModel, Field, ValidationError, model_validator

import sector_financials as sf
from verification_registry import (
    check_current_debt_preconditions,
    evaluate_registered_rule,
    get_registered_rule,
    load_verification_registry,
)

DEFAULT_GROQ_MODEL = "qwen/qwen3.8-27b"
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_TOOL_TOKEN_BUDGET = 2500
DEFAULT_PROMPT_TOKEN_BUDGET = 5500
DEFAULT_MAX_RETRY_WAIT_SECONDS = 60.0

ProposalStatus = Literal["resolved_candidate", "partial_resolution", "insufficient_evidence", "policy_review_required"]
MetricName = Literal["current_debt_usd_m", "capex_ytd_usd_m"]
Decision = Literal["accept_for_human_review", "partial_resolution", "reject", "abstain"]

USD_MILLION = Decimal("1000000")
DEBT_CONCEPTS = {
    "DebtCurrent",
    "ShortTermBorrowings",
    "LongTermDebtCurrent",
    "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "FinanceLeaseLiabilityCurrent",
    "ConvertibleDebtCurrent",
    "LongTermDebtAndCapitalLeaseObligations",
    "LongTermDebt",
    "CommercialPaperAndBankLoans",
    "NotesPayable",
}
_DEBT_PHRASES = (
    "current debt",
    "short term debt",
    "short-term debt",
    "short term borrowings",
    "commercial paper",
    "notes payable",
    "current portion",
    "long term debt",
    "maturities",
)
_CAPEX_PHRASES = (
    "capital expenditure",
    "capital expenditures",
    "property plant",
    "property and equipment",
    "productive assets",
    "additions to property",
    "capex",
)
_GROQ_RESET_AT: float = 0.0


def _iso_period(period: str) -> str:
    s = period.strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


class EvidenceItem(BaseModel):
    """Trusted evidence item constructed directly from parsed SEC FSDS facts (USD-only, consolidated)."""

    evidence_id: str = Field(min_length=1)
    cik: str = Field(min_length=1)
    accession: str = Field(min_length=1)
    period_end: str = Field(min_length=1)
    concept: str = Field(min_length=1)
    version: str = ""
    dimensions: str = ""
    quarters: int = 0
    value: Decimal | None = None
    conflict: bool = False
    candidate_values: list[Decimal] = Field(default_factory=list)
    unit: str = "USD"
    scale: int = 1
    statement_label: str = ""
    source_ref: str = ""
    source_refs: list[str] = Field(default_factory=list)


class PartialResolutionDetails(BaseModel):
    """Evidence-supported alternative figure/estimate when exact verification is impossible (excluded from official metrics)."""

    alternative_value_usd_m: Decimal
    measurement_basis: str = Field(min_length=1)
    calculation: str = Field(min_length=1)
    assumptions: list[str] = Field(min_length=1)
    source_refs: list[str] = Field(min_length=1)
    uncertainty: str = Field(min_length=1)


class InvestigationProposal(BaseModel):
    """Structured AI investigation proposal for a single filing exception."""

    accession: str = Field(min_length=1)
    period_end: str = Field(min_length=1)
    metric: MetricName
    scope: str = "consolidated"
    status: ProposalStatus
    proposed_value: Decimal | None = None
    units: Literal["USD_M"] = "USD_M"
    rule_id: str | None = None
    rule_version: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    partial_resolution: PartialResolutionDetails | None = None
    explanation: str = ""

    @model_validator(mode="after")
    def _validate_status_value_and_evidence(self) -> "InvestigationProposal":
        if self.status == "resolved_candidate":
            if self.proposed_value is None:
                raise ValueError("resolved_candidate requires a non-null proposed_value")
            if not self.evidence_ids:
                raise ValueError("resolved_candidate requires at least one evidence_id")
            if self.partial_resolution is not None:
                raise ValueError("resolved_candidate must have partial_resolution=None")
        elif self.status == "partial_resolution":
            if self.proposed_value is not None:
                raise ValueError("partial_resolution must have proposed_value=None")
            if self.partial_resolution is None:
                raise ValueError("partial_resolution requires partial_resolution details")
            if not self.evidence_ids:
                raise ValueError("partial_resolution requires at least one evidence_id")
        elif self.proposed_value is not None:
            raise ValueError(f"{self.status} must have proposed_value=None")
        return self


class VerificationResult(BaseModel):
    """Deterministic verification outcome for an AI investigation proposal."""

    decision: Decision
    verified_value_usd_m: Decimal | None = None
    reconciliation_basis: str = ""
    rule_id: str = ""
    rule_version: str = ""
    calculation_trace: dict[str, Any] = Field(default_factory=dict)
    reason: str


class DisclosureFact(BaseModel):
    """Structured fact extracted from SEC footnote/supplementary disclosures (XBRL-prioritized)."""

    fact_id: str = Field(min_length=1)
    accession: str = Field(min_length=1)
    cik: str = Field(min_length=1)
    extraction_method: Literal["xbrl_tagged", "html_table"]
    concept: str = ""
    version: str = ""
    table_headers: list[str] = Field(default_factory=list)
    row_label: str = ""
    period: str = ""
    unit: str = "USD"
    scale: int = 1
    dimensions: str = ""
    measurement_basis: str = ""
    value: Decimal | None = None
    is_explicit_zero: bool = False
    is_missing: bool = False
    conflict: bool = False
    candidate_values: list[Decimal] = Field(default_factory=list)
    conflict_sources: list[dict[str, Any]] = Field(default_factory=list)
    ambiguous_header: bool = False
    source_ref: str = ""


def compact_disclosure_ref(fact: DisclosureFact) -> dict[str, Any]:
    """Build a token-efficient reference to a trusted DisclosureFact."""
    ref: dict[str, Any] = {
        "fact_id": fact.fact_id,
        "extraction_method": fact.extraction_method,
        "row_label": fact.row_label,
        "table_headers": fact.table_headers,
        "period": fact.period,
        "unit": fact.unit,
        "scale": fact.scale,
        "source_ref": fact.source_ref,
    }
    if fact.concept:
        ref["concept"] = fact.concept
    if fact.dimensions:
        ref["dimensions"] = fact.dimensions
    if fact.measurement_basis:
        ref["measurement_basis"] = fact.measurement_basis
    if fact.ambiguous_header:
        ref["ambiguous_header"] = True
    if fact.conflict:
        ref["conflict"] = True
        ref["candidate_values"] = [str(v) for v in fact.candidate_values]
        if fact.conflict_sources:
            ref["conflict_sources"] = fact.conflict_sources
    elif fact.is_missing:
        ref["value"] = None
        ref["missing"] = True
    else:
        ref["value"] = str(fact.value)
    return ref


def build_evidence_from_record(record: dict[str, Any], source_ref: str = "sec_fsds") -> dict[str, EvidenceItem]:
    """Construct EvidenceItems from a `sector_financials.read_quarter` record (USD-only, consolidated)."""
    accession = record.get("adsh") or record["accession"]
    cik = record["cik"].zfill(10)
    period_end = _iso_period(record.get("period") or record["period_end"])
    line_meta: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for line in record.get("lines", []):
        line_meta.setdefault((line["tag"], line["version"]), []).append(line)

    items: dict[str, EvidenceItem] = {}

    def _add(concept: str, version: str, quarters: int, dimensions: str, raw_vals: list[str]) -> None:
        metas = line_meta.get((concept, version), [])
        labels: list[str] = []
        refs: list[str] = []
        for meta in metas:
            stmt = meta.get("stmt", "")
            plabel = meta.get("plabel", concept)
            lbl = f"{stmt}: {plabel}" if stmt else plabel
            if lbl not in labels:
                labels.append(lbl)
            report = meta.get("report", "")
            line_no = meta.get("line", "")
            loc = f"{source_ref}#{accession}" + (f":R{report}:L{line_no}" if report or line_no else "")
            if loc not in refs:
                refs.append(loc)
        if not refs:
            refs = [f"{source_ref}#{accession}"]
        unique_vals = sorted({Decimal(v) for v in raw_vals})
        is_conflict = len(unique_vals) != 1
        eid = f"{accession}|{period_end}|{concept}|{version}|{dimensions or 'undimensioned'}|{quarters}"
        items[eid] = EvidenceItem(
            evidence_id=eid,
            cik=cik,
            accession=accession,
            period_end=period_end,
            concept=concept,
            version=version,
            dimensions=dimensions,
            quarters=quarters,
            value=None if is_conflict else unique_vals[0],
            conflict=is_conflict,
            candidate_values=unique_vals if is_conflict else [],
            unit="USD",
            scale=1,
            statement_label="; ".join(labels) if labels else concept,
            source_ref="; ".join(refs),
            source_refs=refs,
        )

    for key, vals in record.get("facts", {}).items():
        concept, version, qtrs = key.split("|", 2)
        _add(concept, version, int(qtrs), "", vals)

    for key, vals in record.get("scoped_facts", {}).items():
        concept, version, qtrs, segment = key.split("|", 3)
        _add(concept, version, int(qtrs), segment, vals)

    return items


def _parse_reconciled_components(tags_str: str) -> list[tuple[str, str]]:
    """Parse 'Tag[dim]+Tag2' into [(concept, dimensions), ...]."""
    out: list[tuple[str, str]] = []
    for part in tags_str.split("+"):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"([^\[]+)\[([^\]]+)\]", part)
        out.append((m.group(1), m.group(2)) if m else (part, ""))
    return out


def _expected_component_values(
    record: dict[str, Any], components: list[tuple[str, str]], quarters: int
) -> dict[tuple[str, str], Decimal] | None:
    """Look up the exact raw USD fact values in `record` for each reconciled (concept, dimensions)."""
    expected: dict[tuple[str, str], Decimal] = {}
    for concept, dims in components:
        vals: set[Decimal] = set()
        if dims:
            prefix = f"{concept}|"
            suffix = f"|{quarters}|{dims}"
            for k, raw_list in record.get("scoped_facts", {}).items():
                if k.startswith(prefix) and k.endswith(suffix):
                    vals.update(Decimal(v) for v in raw_list)
        else:
            prefix = f"{concept}|"
            suffix = f"|{quarters}"
            for k, raw_list in record.get("facts", {}).items():
                if k.startswith(prefix) and k.endswith(suffix):
                    vals.update(Decimal(v) for v in raw_list)
        if len(vals) != 1:
            return None
        expected[(concept, dims)] = next(iter(vals))
    return expected


def verify_proposal(
    proposal: InvestigationProposal,
    retrieved_evidence: dict[str, EvidenceItem],
    record: dict[str, Any],
    quarter: int = 4,
    disclosure_facts: dict[str, DisclosureFact] | None = None,
) -> VerificationResult:
    """Verify evidence identity/context/values, registered US GAAP rule preconditions, and deterministic reconciliation."""
    rec_acc = record.get("adsh") or record.get("accession")
    rec_period = _iso_period(record.get("period") or record.get("period_end", ""))
    rec_cik = record["cik"].zfill(10)
    if rec_acc != proposal.accession or rec_period != proposal.period_end:
        return VerificationResult(decision="reject", reason="deterministic record accession/period_end mismatch")

    if proposal.status == "partial_resolution":
        pr = proposal.partial_resolution
        assert pr is not None
        bound_refs: list[dict[str, Any]] = []
        for eid in proposal.evidence_ids:
            ev_item = retrieved_evidence.get(eid)
            df_item = disclosure_facts.get(eid) if disclosure_facts else None
            if ev_item is not None:
                if ev_item.accession != proposal.accession or ev_item.cik != rec_cik:
                    return VerificationResult(decision="reject", reason=f"evidence {eid} filing/CIK mismatch")
                bound_refs.append({"evidence_id": eid, "source_ref": ev_item.source_ref})
            elif df_item is not None:
                if df_item.accession != proposal.accession or df_item.cik != rec_cik:
                    return VerificationResult(decision="reject", reason=f"disclosure {eid} filing/CIK mismatch")
                bound_refs.append({"evidence_id": eid, "source_ref": df_item.source_ref})
            else:
                return VerificationResult(decision="reject", reason=f"missing evidence_id: {eid}")

        rule_meta = get_registered_rule(proposal.rule_id, proposal.rule_version) if proposal.rule_id else None
        trace = {
            "rule_id": proposal.rule_id or "",
            "rule_version": (rule_meta or {}).get("version") or proposal.rule_version or "",
            "accounting_references": (rule_meta or {}).get("accounting_references", []),
            "measurement_basis": pr.measurement_basis,
            "calculation": pr.calculation,
            "assumptions": pr.assumptions,
            "uncertainty": pr.uncertainty,
            "bound_evidence": bound_refs,
            "excluded_from_official_metrics": True,
        }
        return VerificationResult(
            decision="partial_resolution",
            verified_value_usd_m=None,
            reconciliation_basis=pr.measurement_basis,
            rule_id=trace["rule_id"],
            rule_version=trace["rule_version"],
            calculation_trace=trace,
            reason=f"partial resolution (excluded from official metrics): {pr.uncertainty}",
        )

    if proposal.status != "resolved_candidate":
        for eid in proposal.evidence_ids:
            ev_item = retrieved_evidence.get(eid)
            df_item = disclosure_facts.get(eid) if disclosure_facts else None
            if ev_item is not None:
                if ev_item.accession != proposal.accession or ev_item.cik != rec_cik:
                    return VerificationResult(decision="reject", reason=f"evidence {eid} filing/CIK mismatch")
            elif df_item is not None:
                if df_item.accession != proposal.accession or df_item.cik != rec_cik:
                    return VerificationResult(decision="reject", reason=f"disclosure {eid} filing/CIK mismatch")
            else:
                return VerificationResult(decision="reject", reason=f"missing evidence_id: {eid}")
        return VerificationResult(
            decision="abstain",
            rule_id=proposal.rule_id or "",
            rule_version=proposal.rule_version or "",
            reason=f"abstained under {proposal.status}: {proposal.explanation or 'human review required'}",
        )

    expected_qtrs = 0 if proposal.metric == "current_debt_usd_m" else quarter
    bound: list[EvidenceItem] = []
    for eid in proposal.evidence_ids:
        item = retrieved_evidence.get(eid)
        if item is None:
            return VerificationResult(decision="reject", reason=f"missing evidence_id: {eid}")
        if item.accession != proposal.accession or item.cik != rec_cik:
            return VerificationResult(decision="reject", reason=f"evidence {eid} filing/CIK mismatch")
        if item.period_end != proposal.period_end:
            return VerificationResult(decision="reject", reason=f"evidence {eid} period_end {item.period_end} != {proposal.period_end}")
        if item.unit != "USD":
            return VerificationResult(decision="reject", reason=f"evidence {eid} unsupported unit {item.unit}")
        if item.quarters != expected_qtrs:
            return VerificationResult(decision="reject", reason=f"evidence {eid} quarters {item.quarters} != {expected_qtrs}")
        if item.conflict or item.value is None:
            return VerificationResult(decision="reject", reason=f"conflicting source values for {eid}: {item.candidate_values}")
        bound.append(item)

    rule_trace: dict[str, Any] = {}
    resolved_rule_id = proposal.rule_id or (
        ("CD-DIRECT-001" if len(bound) == 1 else "CD-SUM-002")
        if proposal.metric == "current_debt_usd_m"
        else "CAPEX-DIRECT-001"
    )
    resolved_rule_ver = proposal.rule_version or ("1.0.0" if not proposal.rule_id else "")
    rule_res: dict[str, Any] | None = None
    if resolved_rule_id:
        rule_res = evaluate_registered_rule(
            rule_id=resolved_rule_id,
            rule_version=resolved_rule_ver or None,
            metric=proposal.metric,
            bound_items=bound,
            record=record,
            quarter=quarter,
            disclosure_facts=disclosure_facts,
        )
        rule_trace = rule_res.get("trace", {})
        if not rule_res.get("ok"):
            if proposal.rule_id:
                return VerificationResult(
                    decision="reject",
                    rule_id=resolved_rule_id,
                    rule_version=resolved_rule_ver,
                    calculation_trace=rule_trace,
                    reason=rule_res.get("reason", "registered rule validation failed"),
                )
            rule_res = None
        else:
            resolved_rule_ver = rule_trace.get("rule_version", resolved_rule_ver)

    if rule_res and rule_res.get("ok") and rule_res.get("value_usd_m") is not None:
        verified_m = rule_res["value_usd_m"]
        tags_str = rule_res["tags_str"]
        basis = rule_res["basis"]
    else:
        if proposal.metric == "current_debt_usd_m":
            raw_val, tags_str, basis, _, _, issue = sf.resolve_current_debt(record)
        else:
            raw_val, tags_str, basis = sf.resolve_capex_ytd(record, quarter)
            issue = "no verified PP&E CapEx total" if raw_val is None else ""

        if raw_val is None:
            return VerificationResult(decision="reject", reason=f"deterministic reconciliation failed: {issue or 'unresolved'}")
        verified_m = raw_val / USD_MILLION
    if verified_m != proposal.proposed_value:
        return VerificationResult(
            decision="reject",
            verified_value_usd_m=verified_m,
            reconciliation_basis=basis,
            reason=f"proposed_value {proposal.proposed_value} != deterministic {verified_m}",
        )

    components = _parse_reconciled_components(tags_str)
    expected_vals = _expected_component_values(record, components, expected_qtrs)
    if expected_vals is None:
        return VerificationResult(decision="reject", reason="unable to bind reconciled component facts in record")

    bound_by_key: dict[tuple[str, str], EvidenceItem] = {}
    for item in bound:
        key = (item.concept, item.dimensions)
        if key in bound_by_key:
            return VerificationResult(decision="reject", reason=f"duplicate/overlapping evidence for {key}")
        bound_by_key[key] = item

    for key, exp_raw in expected_vals.items():
        cited = bound_by_key.get(key)
        if cited is None:
            return VerificationResult(decision="reject", reason=f"missing cited evidence for reconciled fact {key}")
        if cited.value * cited.scale != exp_raw:
            return VerificationResult(
                decision="reject",
                reason=f"altered value for {key}: evidence {cited.value * cited.scale} != source {exp_raw}",
            )

    if proposal.metric == "current_debt_usd_m":
        extra_debt = [
            item for item in bound
            if item.concept in DEBT_CONCEPTS and (item.concept, item.dimensions) not in expected_vals
        ]
        if extra_debt:
            return VerificationResult(
                decision="reject",
                reason=f"overlapping debt components cited: {[e.evidence_id for e in extra_debt]}",
            )

    return VerificationResult(
        decision="accept_for_human_review",
        verified_value_usd_m=verified_m,
        reconciliation_basis=basis,
        rule_id=resolved_rule_id,
        rule_version=resolved_rule_ver,
        calculation_trace=rule_trace,
        reason=f"matched deterministic {basis} ({verified_m} {proposal.units})",
    )


def build_deterministic_partial_resolution(
    record: dict[str, Any],
    metric: MetricName,
    evidence: dict[str, EvidenceItem],
    disclosure_facts: dict[str, DisclosureFact] | None = None,
) -> PartialResolutionDetails | None:
    """Deterministically construct an evidence-supported partial finding when exact verification abstains."""
    if metric != "current_debt_usd_m":
        return None

    # 1. Segment-scoped current debt components without consolidated total (e.g. PACCAR Financial Services)
    seg_items = [
        it for it in evidence.values()
        if it.quarters == 0 and it.unit == "USD" and it.dimensions and it.value is not None and not it.conflict and it.concept in DEBT_CONCEPTS
    ]
    if seg_items:
        total_m = sum(it.value for it in seg_items) / USD_MILLION
        parts = " + ".join(f"{it.concept}={it.value / USD_MILLION}" for it in seg_items)
        dims = ", ".join(sorted({it.dimensions for it in seg_items}))
        # Distinguish current-year principal maturities in footnotes from total segment borrowings (which include multi-year notes)
        maturity_facts = [
            df for df in (disclosure_facts or {}).values()
            if df.value is not None and not df.conflict and (
                "NextTwelveMonths" in df.concept
                or "within one year" in df.row_label.lower()
                or "maturities" in df.measurement_basis.lower()
            )
        ]
        refs = [it.source_ref for it in seg_items if it.source_ref]
        if maturity_facts:
            mat = maturity_facts[0]
            mat_m = mat.value * Decimal(mat.scale) / USD_MILLION
            refs.append(mat.source_ref)
            calc_str = f"Current-year principal/maturity ({mat.row_label}): {mat_m} USD_M vs Total segment borrowings ({parts}): {total_m} USD_M ({dims})"
            basis_str = "current_year_maturities_distinguished_from_total_segment_borrowings"
            unc_str = (
                f"Total segment borrowings ({total_m} USD_M) include multi-year term notes beyond 12 months; "
                f"footnote maturity ({mat_m} USD_M) reflects {mat.measurement_basis or 'principal/amortized cost'} and excludes unreported segments."
            )
        else:
            calc_str = f"Total segment borrowings ({parts}) = {total_m} USD_M ({dims})"
            basis_str = "total_segment_borrowings_including_multi_year_notes"
            unc_str = (
                f"Scoped to {dims}; includes multi-year NotesPayable/term borrowings not separated into current-year maturities "
                "and excludes unreported operating segments."
            )
        return PartialResolutionDetails(
            alternative_value_usd_m=total_m,
            measurement_basis=basis_str,
            calculation=calc_str,
            assumptions=["Distinguished segment-scoped total borrowings from consolidated current-year debt carrying value."],
            source_refs=[r for r in refs if r],
            uncertainty=unc_str,
        )

    # 2. No DebtCurrent reported, but balance-sheet LongTermDebtNoncurrent / OperatingLease / footnote debt exist (e.g. PBF Energy)
    ltd = [it for it in evidence.values() if it.concept == "LongTermDebtNoncurrent" and not it.dimensions and it.value is not None]
    op_lease = [it for it in evidence.values() if it.concept == "OperatingLeaseLiabilityCurrent" and not it.dimensions and it.value is not None]
    fn_gross = [
        df for df in (disclosure_facts or {}).values()
        if df.concept == "DebtInstrumentCarryingAmount" and df.value is not None
    ]
    if ltd or op_lease or fn_gross:
        calc_parts: list[str] = []
        refs: list[str] = []
        if ltd:
            ltd_m = ltd[0].value / USD_MILLION
            calc_parts.append(f"LongTermDebtNoncurrent(BS)={ltd_m} USD_M")
            refs.append(ltd[0].source_ref)
        if fn_gross:
            gross_m = fn_gross[0].value * Decimal(fn_gross[0].scale) / USD_MILLION
            calc_parts.append(f"FootnoteGrossDebt={gross_m} USD_M")
            if ltd:
                calc_parts.append(f"UnamortizedGap={gross_m - (ltd[0].value / USD_MILLION)} USD_M")
            refs.append(fn_gross[0].source_ref)
        if op_lease:
            lease_m = op_lease[0].value / USD_MILLION
            calc_parts.append(f"OperatingLeaseLiabilityCurrent={lease_m} USD_M (excluded under ASC 842)")
            refs.append(op_lease[0].source_ref)
        return PartialResolutionDetails(
            alternative_value_usd_m=Decimal("0"),
            measurement_basis="no_balance_sheet_current_debt_with_long_term_and_lease_context",
            calculation="; ".join(calc_parts),
            assumptions=["No standalone DebtCurrent line reported on balance sheet; operating leases excluded under ASC 842-20-45-1."],
            source_refs=[r for r in refs if r],
            uncertainty="Current debt carrying value is not separately reported on the balance sheet; principal vs carrying reconciliation is incomplete.",
        )
    return None


class GroqInvestigationOutcome(BaseModel):
    """Result of a Groq-backed investigation including usage, latency, tool trace and verification."""

    model: str
    proposal: InvestigationProposal | None = None
    verification: VerificationResult | None = None
    tool_trace: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    error: str = ""
    retry_after: float | None = None


def load_groq_config(env_path: Path | None = None) -> tuple[str, str]:
    """Load (api_key, model) from env vars or gitignored .env.local without logging secrets."""
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    model = os.environ.get("GROQ_MODEL", "").strip()
    if env_path is None:
        env_path = Path(__file__).resolve().parents[1] / "credit-monitor-web" / ".env.local"
    if (not api_key or not model) and env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if "=" not in line or line.lstrip().startswith("#"):
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip("\"'")
            if k == "GROQ_API_KEY" and not api_key:
                api_key = v
            elif k == "GROQ_MODEL" and not model:
                model = v
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")
    return api_key, model or DEFAULT_GROQ_MODEL


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return default


def get_token_budgets(
    tool_token_budget: int | None = None,
    prompt_token_budget: int | None = None,
) -> tuple[int, int]:
    """Return (tool_token_budget, prompt_token_budget) from args or env vars."""
    t_budget = tool_token_budget if tool_token_budget is not None else _env_int("GROQ_TOOL_TOKEN_BUDGET", DEFAULT_TOOL_TOKEN_BUDGET)
    p_budget = prompt_token_budget if prompt_token_budget is not None else _env_int("GROQ_PROMPT_TOKEN_BUDGET", DEFAULT_PROMPT_TOKEN_BUDGET)
    return max(1, t_budget), max(1, p_budget)


def estimate_tokens(value: Any) -> int:
    """Dependency-free deterministic token estimator (~4 chars/token)."""
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), default=str)
    return max(1, (len(text) + 3) // 4) if text else 0


def compact_evidence_ref(item: EvidenceItem) -> dict[str, Any]:
    """Build a token-efficient evidence reference while retaining essential verification context."""
    ref: dict[str, Any] = {
        "evidence_id": item.evidence_id,
        "concept": item.concept,
        "quarters": item.quarters,
        "unit": item.unit,
        "label": item.statement_label,
    }
    if item.dimensions:
        ref["dimensions"] = item.dimensions
    if item.scale != 1:
        ref["scale"] = item.scale
    if item.conflict:
        ref["conflict"] = True
        ref["candidate_values"] = [str(v) for v in item.candidate_values]
    elif item.value is not None:
        ref["value"] = str(item.value)
    else:
        ref["value"] = None
    return ref


def _split_camel_and_tokens(text: str) -> tuple[str, list[str]]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    spaced = re.sub(r"[^a-zA-Z0-9]+", " ", spaced).lower().strip()
    tokens = [t for t in spaced.split() if len(t) >= 2]
    return spaced, tokens


def _reconciled_component_keys(
    record: dict[str, Any] | None,
    metric: MetricName | None,
    quarter: int,
) -> set[tuple[str, str]]:
    """Identify reconciled component (concept, dimensions) pairs via existing deterministic resolvers."""
    if not record or metric is None:
        return set()
    try:
        if metric == "current_debt_usd_m":
            raw_val, tags_str, _, _, _, _ = sf.resolve_current_debt(record)
        else:
            raw_val, tags_str, _ = sf.resolve_capex_ytd(record, quarter)
    except Exception:
        return set()
    if raw_val is None or not tags_str or tags_str == "none":
        return set()
    return set(_parse_reconciled_components(tags_str))


def rank_evidence_items(
    evidence: dict[str, EvidenceItem],
    *,
    query: str = "",
    metric: MetricName | None = None,
    quarter: int = 4,
    record: dict[str, Any] | None = None,
) -> list[list[EvidenceItem]]:
    """Rank financial evidence by phrases, metric relevance, filing context, and statement labels, preserving related groups."""
    q_norm, q_tokens = _split_camel_and_tokens(query)
    if "debt" in q_tokens:
        q_tokens = list(dict.fromkeys([*q_tokens, "borrowings", "commercial", "paper", "notes", "payable", "lease", "liabilities"]))
    if "capex" in q_tokens:
        q_tokens = list(dict.fromkeys([*q_tokens, "capital", "property", "plant", "equipment", "additions", "acquire", "investing"]))
    reconciled_keys = _reconciled_component_keys(record, metric, quarter)

    if metric == "current_debt_usd_m":
        metric_concepts = DEBT_CONCEPTS | {"LongTermDebtNoncurrent", "DebtAndCapitalLeaseObligations"}
        metric_phrases = _DEBT_PHRASES
        expected_stmt, expected_qtrs = "BS", 0
    elif metric == "capex_ytd_usd_m":
        metric_concepts = set(sf.CAPEX_TAGS)
        metric_phrases = _CAPEX_PHRASES
        expected_stmt, expected_qtrs = "CF", quarter
    else:
        metric_concepts = DEBT_CONCEPTS | set(sf.CAPEX_TAGS)
        metric_phrases = _DEBT_PHRASES + _CAPEX_PHRASES
        expected_stmt, expected_qtrs = "", None

    scored: dict[str, tuple[int, bool, EvidenceItem]] = {}
    groups: dict[tuple[Any, ...], list[EvidenceItem]] = {}
    for item in evidence.values():
        concept_text, concept_tokens = _split_camel_and_tokens(item.concept)
        label_text, label_tokens = _split_camel_and_tokens(item.statement_label)
        dim_text, dim_tokens = _split_camel_and_tokens(item.dimensions)
        combined = f"{concept_text} {label_text} {dim_text}"

        score = 0
        query_matched = not q_norm
        if q_norm:
            if q_norm in combined:
                score += 40
                query_matched = True
            for tok in q_tokens:
                if tok in concept_tokens or tok in concept_text:
                    score += 8
                    query_matched = True
                if tok in label_tokens or tok in label_text:
                    score += 6
                    query_matched = True
                if tok in dim_tokens or tok in dim_text:
                    score += 4
                    query_matched = True

        for phrase in metric_phrases:
            if phrase in concept_text or phrase in label_text:
                score += 15
        if item.concept in metric_concepts:
            score += 30
        if (item.concept, item.dimensions) in reconciled_keys:
            score += 50
        if expected_qtrs is not None:
            score += 15 if item.quarters == expected_qtrs else -10
        if expected_stmt and f"{expected_stmt}:" in item.statement_label:
            score += 12
        if not item.dimensions:
            score += 8
        elif "BusinessSegments=" in item.dimensions:
            score += 4
        if item.statement_label and item.statement_label != item.concept:
            score += 2

        scored[item.evidence_id] = (score, query_matched, item)
        if (item.concept, item.dimensions) in reconciled_keys:
            g_key: tuple[Any, ...] = ("__reconciled__", item.quarters)
        else:
            # Keep consolidated totals and all segment/dimension breakdowns of (concept, quarters) together.
            g_key = (item.concept, item.quarters)
        groups.setdefault(g_key, []).append(item)

    ranked_groups: list[tuple[tuple[int, int, str], list[EvidenceItem]]] = []
    for g_key, items in groups.items():
        if q_norm and not any(scored[it.evidence_id][1] for it in items):
            continue
        sorted_items = sorted(
            items,
            key=lambda it: (scored[it.evidence_id][0], 1 if not it.dimensions else 0, it.evidence_id),
            reverse=True,
        )
        max_s = max(scored[it.evidence_id][0] for it in sorted_items)
        sum_top = sum(scored[it.evidence_id][0] for it in sorted_items[:3])
        ranked_groups.append(((max_s, sum_top, str(g_key)), sorted_items))

    ranked_groups.sort(key=lambda pair: pair[0], reverse=True)
    return [grp for _, grp in ranked_groups]


def select_evidence_within_budget(
    groups: list[list[EvidenceItem]],
    token_budget: int,
) -> tuple[list[dict[str, Any]], bool, int]:
    """Pack compact evidence refs by whole related groups without exceeding token_budget."""
    selected: list[dict[str, Any]] = []
    used = 2  # []
    returned_groups = 0
    truncated = False

    for grp in groups:
        grp_refs = [compact_evidence_ref(it) for it in grp]
        grp_tokens = estimate_tokens(grp_refs)
        if used + grp_tokens <= token_budget:
            selected.extend(grp_refs)
            used += grp_tokens
            returned_groups += 1
            continue
        # If even the first group doesn't fit whole, pack top-ranked items from it within budget.
        if not selected:
            for ref in grp_refs:
                ref_tok = estimate_tokens(ref)
                if used + ref_tok <= token_budget:
                    selected.append(ref)
                    used += ref_tok
                else:
                    break
            if selected:
                returned_groups = 1
        truncated = True
        break

    return selected, truncated, returned_groups


class GroqHttpError(RuntimeError):
    """HTTP error from Groq API carrying status code and optional retry-after seconds."""

    def __init__(
        self,
        status_code: int,
        message: str,
        retry_after: float | None = None,
        oversized: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.oversized = oversized


def _is_oversized_429(detail: str) -> bool:
    """Return True when a 429 error indicates a single request exceeded the provider TPM/ITPM limit."""
    m = re.search(r"Limit\s+(\d+)\D+Used\s+(\d+)\D+Requested\s+(\d+)", detail, flags=re.IGNORECASE)
    if not m:
        return False
    limit_val, _used_val, req_val = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return limit_val > 0 and req_val > limit_val


def _parse_duration_seconds(raw: str) -> float | None:
    s = raw.strip().lower()
    if not s:
        return None
    try:
        return max(0.0, float(s))
    except ValueError:
        pass
    total = 0.0
    matched = False
    for val, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h)", s):
        matched = True
        num = float(val)
        if unit == "ms":
            total += num / 1000.0
        elif unit == "s":
            total += num
        elif unit == "m":
            total += num * 60.0
        elif unit == "h":
            total += num * 3600.0
    return total if matched else None


def _parse_retry_delay(err: HTTPError, detail: str) -> float | None:
    """Select reset delay for the genuinely exhausted quota(s), avoiding unrelated RPD windows on TPM 429s."""
    delays: list[float] = []
    detail_low = detail.lower()
    m = re.search(r"try again in\s+([0-9hms.\s]+)", detail, flags=re.IGNORECASE)
    if m:
        parsed = _parse_duration_seconds(m.group(1))
        if parsed is not None:
            delays.append(parsed)

    if err.headers:
        ra = err.headers.get("Retry-After")
        if ra:
            parsed = _parse_duration_seconds(ra)
            if parsed is not None:
                delays.append(parsed)

        rem_tok_raw = err.headers.get("x-ratelimit-remaining-tokens")
        rem_req_raw = err.headers.get("x-ratelimit-remaining-requests")
        rem_tok = int(rem_tok_raw) if rem_tok_raw and rem_tok_raw.strip().isdigit() else None
        rem_req = int(rem_req_raw) if rem_req_raw and rem_req_raw.strip().isdigit() else None

        tokens_exhausted = any(k in detail_low for k in ("token", "tpm", "itpm")) or (rem_tok is not None and rem_tok <= 0)
        reqs_exhausted = any(k in detail_low for k in ("request", "rpm", "rpd")) and "token" not in detail_low and "tpm" not in detail_low and "itpm" not in detail_low
        if rem_req is not None and rem_req <= 0:
            reqs_exhausted = True

        # If neither header/body explicitly identifies the quota, fall back to reset-tokens first, then reset-requests
        if tokens_exhausted or (not reqs_exhausted and err.headers.get("x-ratelimit-reset-tokens")):
            rt = err.headers.get("x-ratelimit-reset-tokens")
            if rt:
                parsed = _parse_duration_seconds(rt)
                if parsed is not None:
                    delays.append(parsed)
        if reqs_exhausted or (not tokens_exhausted and not err.headers.get("x-ratelimit-reset-tokens")):
            rr = err.headers.get("x-ratelimit-reset-requests")
            if rr:
                parsed = _parse_duration_seconds(rr)
                if parsed is not None:
                    delays.append(parsed)

    return max(delays) if delays else None


def _post_groq_chat(
    payload: dict[str, Any],
    api_key: str,
    max_retries: int = 3,
    timeout: int = 60,
    max_retry_wait: float | None = None,
) -> dict[str, Any]:
    """POST to Groq chat completions with 429 capacity-reset deferral and 5xx backoff."""
    global _GROQ_RESET_AT
    if max_retry_wait is None:
        raw_wait = os.environ.get("GROQ_MAX_RETRY_WAIT_SECONDS", "").strip()
        try:
            max_retry_wait = float(raw_wait) if raw_wait else DEFAULT_MAX_RETRY_WAIT_SECONDS
        except ValueError:
            max_retry_wait = DEFAULT_MAX_RETRY_WAIT_SECONDS

    body = json.dumps(payload).encode("utf-8")
    now = time.monotonic()
    if _GROQ_RESET_AT > now:
        time.sleep(min(_GROQ_RESET_AT - now, max_retry_wait))
        _GROQ_RESET_AT = 0.0

    for attempt in range(max_retries):
        req = Request(
            GROQ_API_URL,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "FilingSignal-Prototype/1.0",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                _GROQ_RESET_AT = 0.0
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")[:300]
            if err.code == 413:
                raise GroqHttpError(413, f"Groq HTTP 413: {detail}") from err
            if err.code == 429:
                oversized = _is_oversized_429(detail)
                if oversized:
                    raise GroqHttpError(429, f"Groq HTTP 429 (oversized request): {detail}", oversized=True) from err
                reset_delay = _parse_retry_delay(err, detail)
                delay = reset_delay if reset_delay is not None else 2.0 * (attempt + 1)
                capped = min(delay, max_retry_wait)
                if attempt < max_retries - 1:
                    time.sleep(capped)
                    continue
                if capped > 0:
                    _GROQ_RESET_AT = time.monotonic() + capped
                raise GroqHttpError(429, f"Groq HTTP 429: {detail}", retry_after=delay) from err
            if err.code in (500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise GroqHttpError(err.code, f"Groq HTTP {err.code}: {detail}") from err
        except (URLError, TimeoutError) as err:
            if attempt < max_retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise RuntimeError(f"Groq network error: {err}") from err
    raise RuntimeError("Groq request failed after retries")


def _post_with_413_reduction(
    build_payload: Any,
    api_key: str,
    *,
    max_retries: int = 3,
    max_reductions: int = 3,
) -> dict[str, Any]:
    """Retry HTTP 413 or oversized 429 by progressively reducing payload context before each retry."""
    for level in range(max_reductions + 1):
        try:
            return _post_groq_chat(build_payload(level), api_key, max_retries=max_retries)
        except GroqHttpError as err:
            if (err.status_code == 413 or (err.status_code == 429 and err.oversized)) and level < max_reductions:
                continue
            raise
    raise RuntimeError("Groq request failed after 413 context reduction")


def investigate_with_groq(
    accession: str,
    period_end: str,
    metric: MetricName,
    evidence: dict[str, EvidenceItem],
    record: dict[str, Any],
    quarter: int = 4,
    notes: str = "",
    model: str | None = None,
    api_key: str | None = None,
    prompt_token_budget: int | None = None,
) -> GroqInvestigationOutcome:
    """Send ranked, compact SEC evidence to Groq, validate InvestigationProposal, and run verify_proposal."""
    resolved_key, env_model = load_groq_config() if api_key is None else (api_key, os.environ.get("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL)
    chosen_model = model or env_model
    _, p_budget = get_token_budgets(prompt_token_budget=prompt_token_budget)

    system_prompt = (
        "You are a financial data exception investigator. Output ONLY valid JSON matching the InvestigationProposal schema. "
        "Rules: (1) Cite only exact evidence_id values from the provided evidence list. "
        "(2) For current_debt_usd_m, propose resolved_candidate ONLY if the evidence establishes consolidated current debt carrying value in USD_M; "
        "if only partial/principal/non-consolidated figures exist, return status='insufficient_evidence' with proposed_value=null. "
        "(3) For capex_ytd_usd_m, propose resolved_candidate ONLY for pure PP&E CapEx; "
        "if the tag bundles investments with CapEx, return status='policy_review_required' with proposed_value=null. "
        "(4) Never invent numbers. Convert raw USD (scale=1) to USD_M by dividing by 1,000,000."
    )
    ranked_groups = rank_evidence_items(evidence, metric=metric, quarter=quarter, record=record)
    schema_tokens = estimate_tokens(InvestigationProposal.model_json_schema())
    base_overhead = estimate_tokens(system_prompt) + schema_tokens + 120

    def _build_payload(level: int) -> dict[str, Any]:
        # Reduce budget/groups & notes on HTTP 413 retries
        budget_scale = [1.0, 0.5, 0.25, 0.12][min(level, 3)]
        eff_budget = max(128, int((p_budget - base_overhead) * budget_scale))
        trimmed_notes = notes if level == 0 else (notes[:400] if level == 1 else "")
        notes_tok = estimate_tokens(trimmed_notes)
        ev_budget = max(64, eff_budget - notes_tok)
        compact_ev, _, _ = select_evidence_within_budget(ranked_groups, ev_budget)
        user_payload = {
            "target": {"accession": accession, "period_end": period_end, "metric": metric, "scope": "consolidated", "units": "USD_M"},
            "trusted_sec_evidence": compact_ev,
            "supplemental_public_notes": trimmed_notes,
            "required_schema": InvestigationProposal.model_json_schema(),
        }
        return {
            "model": chosen_model,
            "temperature": 0,
            "max_tokens": 512,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload)},
            ],
        }

    t0 = time.perf_counter()
    try:
        raw = _post_with_413_reduction(_build_payload, resolved_key)
    except Exception as exc:
        return GroqInvestigationOutcome(model=chosen_model, latency_ms=(time.perf_counter() - t0) * 1000, error=str(exc))

    latency_ms = (time.perf_counter() - t0) * 1000
    usage = raw.get("usage", {})
    content = raw.get("choices", [{}])[0].get("message", {}).get("content", "")
    try:
        proposal = InvestigationProposal.model_validate_json(content)
    except (ValidationError, ValueError) as exc:
        return GroqInvestigationOutcome(
            model=chosen_model,
            latency_ms=latency_ms,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            error=f"Invalid InvestigationProposal JSON: {exc}",
        )

    verification = verify_proposal(proposal, evidence, record, quarter=quarter)
    return GroqInvestigationOutcome(
        model=chosen_model,
        proposal=proposal,
        verification=verification,
        latency_ms=round(latency_ms, 1),
        prompt_tokens=usage.get("prompt_tokens", 0),
        completion_tokens=usage.get("completion_tokens", 0),
        total_tokens=usage.get("total_tokens", 0),
    )


def _load_sec_user_agent(env_path: Path | None = None) -> str:
    agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not agent:
        if env_path is None:
            env_path = Path(__file__).resolve().parents[1] / "credit-monitor-web" / ".env.local"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("SEC_USER_AGENT="):
                    agent = line.split("=", 1)[1].strip().strip("\"'")
                    break
    return agent or "FilingSignal-Prototype/1.0 (research@example.com)"


def _clean_html_text(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw)
    txt = re.sub(r"&nbsp;|&#160;", " ", txt).replace("&amp;", "&")
    return re.sub(r"\s+", " ", txt).strip()


def _html_table_to_text(html: str, max_chars: int = 2500) -> str:
    rows: list[str] = []
    for tr in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html, flags=re.IGNORECASE):
        cells = [_clean_html_text(td) for td in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.IGNORECASE)]
        cells = [c for c in cells if c]
        if cells:
            rows.append(" | ".join(cells))
    return "\n".join(rows)[:max_chars]


def _parse_numeric_cell(raw: str) -> tuple[Decimal | None, bool, bool]:
    """Parse cell text into (value, is_explicit_zero, is_missing), distinguishing explicit 0 from missing."""
    s = re.sub(r"\s+", " ", raw).strip()
    if not s or s.lower() in {"-", "—", "–", "n/a", "na", "nil", "none"}:
        return None, False, True
    neg = s.startswith("(") and s.endswith(")")
    cleaned = s.strip("()$ \t").replace(",", "").replace("$", "").strip()
    if not cleaned or cleaned in {"-", "—", "–"}:
        return None, False, True
    try:
        val = Decimal(cleaned)
    except Exception:
        return None, False, False
    if neg and val != 0:
        val = -val
    return val, (val == 0), False


def _detect_unit_scale_basis(texts: list[str]) -> tuple[str, int, str]:
    """Detect (unit, scale, measurement_basis) from table titles/headers."""
    joined = " ".join(texts).lower()
    scale = 1
    if "billion" in joined:
        scale = 1_000_000_000
    elif "million" in joined:
        scale = 1_000_000
    elif "thousand" in joined:
        scale = 1_000
    unit = "USD" if ("$" in joined or "usd" in joined or "dollar" in joined or scale > 1) else ""
    bases = []
    for kw in ("carrying value", "principal", "face value", "fair value", "amortized cost", "maturities", "capital expenditures"):
        if kw in joined:
            bases.append(kw)
    return unit, scale, "; ".join(bases)


def _is_ambiguous_header(header: str) -> bool:
    """Flag headers that lack period/scope specificity (e.g. bare '2025', 'Total', 'Amount')."""
    h = header.strip()
    if not h:
        return True
    if re.fullmatch(r"\d{4}", h):
        return True
    return h.lower() in {"amount", "total", "balance", "other", "value", "unknown"}


def _parse_xbrl_instance_facts(
    xml_text: str,
    accession: str,
    cik: str,
    source_ref: str,
    filename: str = "instance.xml",
) -> list[DisclosureFact]:
    """Extract tagged XBRL facts from an XBRL instance XML document."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    contexts: dict[str, tuple[str, str]] = {}
    units: dict[str, str] = {}
    for elem in root:
        tag = elem.tag.split("}", 1)[-1]
        if tag == "context":
            cid = elem.attrib.get("id", "")
            period_str = ""
            dims: list[str] = []
            for child in elem:
                ctag = child.tag.split("}", 1)[-1]
                if ctag == "period":
                    inst = next((p.text.strip() for p in child if p.tag.split("}", 1)[-1] == "instant" and p.text), "")
                    if inst:
                        period_str = inst
                    else:
                        sd = next((p.text.strip() for p in child if p.tag.split("}", 1)[-1] == "startDate" and p.text), "")
                        ed = next((p.text.strip() for p in child if p.tag.split("}", 1)[-1] == "endDate" and p.text), "")
                        if sd and ed:
                            period_str = f"{sd}..{ed}"
                elif ctag == "entity":
                    for sub in child.iter():
                        if sub.tag.split("}", 1)[-1] == "explicitMember" and sub.text:
                            dim_name = sub.attrib.get("dimension", "").split(":")[-1]
                            mem_name = sub.text.strip().split(":")[-1]
                            dims.append(f"{dim_name}={mem_name};")
            if cid:
                contexts[cid] = (period_str, "".join(sorted(dims)))
        elif tag == "unit":
            uid = elem.attrib.get("id", "")
            measure = next((m.text.strip() for m in elem.iter() if m.tag.split("}", 1)[-1] == "measure" and m.text), "")
            if uid:
                units[uid] = measure.split(":")[-1]

    out: list[DisclosureFact] = []
    for idx, elem in enumerate(root, start=1):
        if "}" not in elem.tag:
            continue
        ns, concept = elem.tag[1:].split("}", 1)
        if concept in {"context", "unit", "schemaRef"} or "contextRef" not in elem.attrib:
            continue
        ctx_id = elem.attrib.get("contextRef", "")
        unit_id = elem.attrib.get("unitRef", "")
        period_str, dims = contexts.get(ctx_id, ("", ""))
        unit_val = units.get(unit_id, "USD")
        is_nil = elem.attrib.get("{http://www.w3.org/2001/XMLSchema-instance}nil", "").lower() == "true"
        if is_nil:
            val, is_zero, is_missing = None, False, True
        else:
            val, is_zero, is_missing = _parse_numeric_cell(elem.text or "")
            if val is None and not is_missing:
                continue
        fid = f"{accession}|{filename}|xbrl|{concept}|{dims or 'undimensioned'}|{period_str}|{idx}"
        out.append(DisclosureFact(
            fact_id=fid,
            accession=accession,
            cik=cik,
            extraction_method="xbrl_tagged",
            concept=concept,
            version=ns,
            table_headers=[period_str] if period_str else [],
            row_label=concept,
            period=period_str,
            unit=unit_val or "USD",
            scale=1,
            dimensions=dims,
            measurement_basis="xbrl_instance",
            value=val,
            is_explicit_zero=is_zero,
            is_missing=is_missing,
            source_ref=f"{source_ref}#{accession}:{filename}:L{idx}",
        ))
    return out


def _parse_sec_report_table(
    html: str,
    fname: str,
    title: str,
    accession: str,
    cik: str,
    source_ref: str,
) -> tuple[list[DisclosureFact], list[DisclosureFact]]:
    """Extract tagged XBRL facts (defref_/ix:nonFraction) and HTML table facts from an SEC R*.htm report."""
    xbrl_facts: list[DisclosureFact] = []
    html_facts: list[DisclosureFact] = []
    rows_html = re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html, flags=re.IGNORECASE)
    if not rows_html:
        return xbrl_facts, html_facts

    col_headers: list[str] = []
    header_texts: list[str] = [title] if title else []
    data_start_idx = 0

    for r_idx, tr in enumerate(rows_html):
        ths = re.findall(r"<th[^>]*>([\s\S]*?)</th>", tr, flags=re.IGNORECASE)
        tds = re.findall(r"<td[^>]*>([\s\S]*?)</td>", tr, flags=re.IGNORECASE)
        if ths and not tds:
            cleaned = [_clean_html_text(h) for h in ths]
            header_texts.extend(c for c in cleaned if c)
            # Use the last multi-column header row as column headers
            if len(cleaned) > 1 or not col_headers:
                col_headers = cleaned
            data_start_idx = r_idx + 1
        elif r_idx == 0 and tds and all("font-weight" in tr.lower() or "class=\"th" in tr.lower() for _ in [1]):
            col_headers = [_clean_html_text(d) for d in tds]
            header_texts.extend(c for c in col_headers if c)
            data_start_idx = 1
        else:
            break

    unit, scale, table_basis = _detect_unit_scale_basis(header_texts)
    if not unit:
        unit = "USD"
    # Drop leading label column header if aligned with row label + value columns
    value_headers = col_headers[1:] if len(col_headers) > 1 else col_headers
    current_dim = ""

    for r_idx, tr in enumerate(rows_html[data_start_idx:], start=data_start_idx + 1):
        cells_raw = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, flags=re.IGNORECASE)
        if not cells_raw:
            continue
        cells_txt = [_clean_html_text(c) for c in cells_raw]
        row_label = cells_txt[0] if cells_txt else ""
        if not row_label:
            continue

        # Detect section/dimension subheader rows (label only, no numeric cells)
        if len(cells_txt) == 1 or all(not c for c in cells_txt[1:]):
            current_dim = f"Section={row_label};"
            continue

        defref_m = re.search(r"defref_([A-Za-z0-9-]+)_([A-Za-z0-9_]+)", tr)
        row_concept = defref_m.group(2) if defref_m else ""
        row_prefix = defref_m.group(1) if defref_m else ""

        for c_idx, cell_raw in enumerate(cells_raw[1:], start=1):
            cell_txt = cells_txt[c_idx]
            hdr = value_headers[c_idx - 1] if c_idx - 1 < len(value_headers) else ""
            ambiguous = _is_ambiguous_header(hdr)

            # Prioritize inline XBRL (<ix:nonFraction>) or defref_ XBRL tag over plain HTML table parsing
            ix_m = re.search(r"<ix:nonFraction\b([^>]*)>([\s\S]*?)</ix:nonFraction>", cell_raw, flags=re.IGNORECASE)
            if ix_m:
                attrs, inner = ix_m.group(1), _clean_html_text(ix_m.group(2))
                name_m = re.search(r'name="([^"]+)"', attrs)
                scale_m = re.search(r'scale="(-?\d+)"', attrs)
                ix_scale = 10 ** int(scale_m.group(1)) if scale_m else scale
                ix_concept = name_m.group(1).split(":")[-1] if name_m else row_concept
                val, is_zero, is_missing = _parse_numeric_cell(inner)
                if val is None and not is_missing:
                    continue
                fid = f"{accession}|{fname}|xbrl|{ix_concept}|{current_dim or 'undimensioned'}|{hdr}|R{r_idx}C{c_idx}"
                xbrl_facts.append(DisclosureFact(
                    fact_id=fid, accession=accession, cik=cik, extraction_method="xbrl_tagged",
                    concept=ix_concept, version=row_prefix, table_headers=header_texts[:4],
                    row_label=row_label, period=hdr, unit=unit, scale=ix_scale,
                    dimensions=current_dim, measurement_basis=table_basis,
                    value=val, is_explicit_zero=is_zero, is_missing=is_missing,
                    ambiguous_header=ambiguous, source_ref=f"{source_ref}#{accession}:{fname}:R{r_idx}:C{c_idx}",
                ))
                continue

            val, is_zero, is_missing = _parse_numeric_cell(cell_txt)
            if val is None and not is_missing:
                continue
            method: Literal["xbrl_tagged", "html_table"] = "xbrl_tagged" if row_concept else "html_table"
            fid = f"{accession}|{fname}|{method}|{row_concept or row_label}|{current_dim or 'undimensioned'}|{hdr}|R{r_idx}C{c_idx}"
            fact = DisclosureFact(
                fact_id=fid, accession=accession, cik=cik, extraction_method=method,
                concept=row_concept, version=row_prefix, table_headers=header_texts[:4],
                row_label=row_label, period=hdr, unit=unit, scale=scale,
                dimensions=current_dim, measurement_basis=table_basis,
                value=val, is_explicit_zero=is_zero, is_missing=is_missing,
                ambiguous_header=ambiguous, source_ref=f"{source_ref}#{accession}:{fname}:R{r_idx}:C{c_idx}",
            )
            (xbrl_facts if method == "xbrl_tagged" else html_facts).append(fact)

    return xbrl_facts, html_facts


def _merge_disclosure_facts(xbrl_facts: list[DisclosureFact], html_facts: list[DisclosureFact]) -> list[DisclosureFact]:
    """Prioritize tagged XBRL facts over HTML table facts and flag conflicting values."""
    xbrl_keys = {
        (re.sub(r"[^a-z0-9]", "", f.row_label.lower()), f.period, f.dimensions, f.value)
        for f in xbrl_facts if f.value is not None
    }
    xbrl_concepts = {
        (f.concept, f.period, f.dimensions)
        for f in xbrl_facts if f.concept
    }
    combined = list(xbrl_facts)
    for hf in html_facts:
        norm_lbl = re.sub(r"[^a-z0-9]", "", hf.row_label.lower())
        if (norm_lbl, hf.period, hf.dimensions, hf.value) in xbrl_keys:
            continue
        if hf.concept and (hf.concept, hf.period, hf.dimensions) in xbrl_concepts:
            continue
        combined.append(hf)

    # Detect conflicting values for the same logical fact key
    grouped: dict[tuple[str, str, str, str], list[DisclosureFact]] = {}
    for f in combined:
        key = (f.concept or re.sub(r"[^a-z0-9]", "", f.row_label.lower()), f.period, f.dimensions, f.measurement_basis)
        grouped.setdefault(key, []).append(f)

    merged: list[DisclosureFact] = []
    for grp in grouped.values():
        non_null_vals = sorted({f.value * f.scale for f in grp if f.value is not None})
        if len(non_null_vals) > 1:
            seen_cs: set[tuple[str, str]] = set()
            c_sources: list[dict[str, Any]] = []
            for f in grp:
                if f.value is None:
                    continue
                scaled_v = str(f.value * f.scale)
                ckey = (scaled_v, f.source_ref)
                if ckey in seen_cs:
                    continue
                seen_cs.add(ckey)
                c_sources.append({
                    "value": scaled_v,
                    "raw_value": str(f.value),
                    "scale": f.scale,
                    "unit": f.unit,
                    "source_ref": f.source_ref,
                    "extraction_method": f.extraction_method,
                    "row_label": f.row_label,
                    "period": f.period,
                })
            base = grp[0].model_copy(update={
                "value": None,
                "is_explicit_zero": False,
                "conflict": True,
                "candidate_values": non_null_vals,
                "conflict_sources": c_sources,
                "source_ref": "; ".join(dict.fromkeys(f.source_ref for f in grp if f.source_ref)),
            })
            merged.append(base)
        else:
            merged.append(grp[0])
    return merged


class SecFilingToolbox:
    """Read-only, cached SEC toolset scoped strictly to a single filing and period with token budgeting."""

    def __init__(
        self,
        record: dict[str, Any],
        source_ref: str = "sec_fsds",
        sec_fetcher: Any = None,
        metric: MetricName | None = None,
        quarter: int = 4,
        tool_token_budget: int | None = None,
    ) -> None:
        self.record = record
        self.accession = record.get("adsh") or record["accession"]
        self.cik = record["cik"].zfill(10)
        self.period_end = _iso_period(record.get("period") or record["period_end"])
        self.metric = metric
        self.quarter = quarter
        self.tool_token_budget, _ = get_token_budgets(tool_token_budget=tool_token_budget)
        self.tool_tokens_used = 0
        self.source_ref = source_ref
        # Retain complete EvidenceItem & DisclosureFact metadata for deterministic verification & inspection.
        self.evidence = build_evidence_from_record(record, source_ref=source_ref)
        self.disclosure_facts: dict[str, DisclosureFact] = {}
        self._fetcher = sec_fetcher
        self._summary_cache: list[tuple[str, str]] | None = None
        self._raw_report_cache: dict[str, str] = {}
        self._report_cache: dict[str, str] = {}
        self._user_agent = _load_sec_user_agent()

    @property
    def remaining_tool_tokens(self) -> int:
        return max(0, self.tool_token_budget - self.tool_tokens_used)

    def _fetch_text(self, filename: str) -> str:
        url = f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{self.accession.replace('-', '')}/{filename}"
        if self._fetcher is not None:
            return self._fetcher(url)
        raw = sf.fetch(url, self._user_agent)
        return raw.decode("utf-8", errors="replace")

    def _load_summary(self) -> list[tuple[str, str]]:
        if self._summary_cache is None:
            xml = self._fetch_text("FilingSummary.xml")
            reports: list[tuple[str, str]] = []
            for block in re.findall(r"<Report[^>]*>([\s\S]*?)</Report>", xml):
                short = re.search(r"<ShortName>(.*?)</ShortName>", block)
                html = re.search(r"<HtmlFileName>(.*?)</HtmlFileName>", block)
                if short and html:
                    reports.append((html.group(1).strip(), short.group(1).strip()))
            self._summary_cache = reports
        return self._summary_cache

    def _score_report_title(self, title: str, q_norm: str, q_tokens: list[str]) -> int:
        t_low, t_tokens = _split_camel_and_tokens(title)
        score = 0
        if q_norm and q_norm in t_low:
            score += 40
        for tok in q_tokens:
            if tok in t_tokens or tok in t_low:
                score += 10
        phrases = _DEBT_PHRASES if self.metric == "current_debt_usd_m" else (_CAPEX_PHRASES if self.metric == "capex_ytd_usd_m" else _DEBT_PHRASES + _CAPEX_PHRASES)
        for p in phrases:
            if p in t_low:
                score += 15
        if any(s in t_low for s in ("balance sheet", "cash flow", "maturities", "debt", "borrowings")):
            score += 8
        return score

    def extract_disclosure_facts(self, query: str = "") -> list[DisclosureFact]:
        """Extract structured footnote facts from matching reports, prioritizing XBRL over HTML tables."""
        q_norm, q_tokens = _split_camel_and_tokens(query)
        reports = self._load_summary()
        scored = [
            (self._score_report_title(title, q_norm, q_tokens), fname, title)
            for fname, title in reports
        ]
        if q_norm:
            scored = [r for r in scored if r[0] > 0]
        scored.sort(key=lambda r: r[0], reverse=True)

        xbrl_all: list[DisclosureFact] = []
        html_all: list[DisclosureFact] = []
        for _, fname, title in scored[:2]:
            if fname not in self._raw_report_cache:
                self._raw_report_cache[fname] = self._fetch_text(fname)
                self._report_cache[fname] = _html_table_to_text(self._raw_report_cache[fname])
            xf, hf = _parse_sec_report_table(
                self._raw_report_cache[fname], fname, title, self.accession, self.cik, self.source_ref
            )
            xbrl_all.extend(xf)
            html_all.extend(hf)

        merged = _merge_disclosure_facts(xbrl_all, html_all)
        for fact in merged:
            self.disclosure_facts[fact.fact_id] = fact
        return merged

    def search_filing_disclosures(self, query: str) -> dict[str, Any]:
        """Rank and search this filing's FilingSummary reports + structured footnote facts within token budget."""
        remaining = self.remaining_tool_tokens
        if remaining <= 40:
            return {"accession": self.accession, "period_end": self.period_end, "disclosures": [], "structured_facts": [], "budget_exhausted": True}

        q_norm, q_tokens = _split_camel_and_tokens(query)
        reports = self._load_summary()
        scored_reports = []
        primary_hint = "balance sheet" if self.metric == "current_debt_usd_m" else "cash flow"
        for fname, title in reports:
            s = self._score_report_title(title, q_norm, q_tokens)
            if primary_hint in title.lower() and "parenthetical" not in title.lower():
                s += 3
            if not q_norm or s > 0:
                scored_reports.append((s, fname, title))
        scored_reports.sort(key=lambda r: r[0], reverse=True)

        structured = self.extract_disclosure_facts(query)
        compact_facts: list[dict[str, Any]] = []
        out = []
        envelope_tokens = estimate_tokens({"accession": self.accession, "period_end": self.period_end, "disclosures": [], "structured_facts": []})
        budget_left = max(0, remaining - envelope_tokens)

        for fact in structured:
            ref = compact_disclosure_ref(fact)
            tok = estimate_tokens(ref)
            if tok <= budget_left // 2 + 80 and tok <= budget_left:
                compact_facts.append(ref)
                budget_left -= tok
            else:
                break

        for _, fname, title in scored_reports[:2]:
            if budget_left <= 30:
                break
            if fname not in self._raw_report_cache:
                self._raw_report_cache[fname] = self._fetch_text(fname)
                self._report_cache[fname] = _html_table_to_text(self._raw_report_cache[fname])
            excerpt = self._report_cache[fname]
            max_chars = max(80, (budget_left - 25) * 4)
            if len(excerpt) > max_chars:
                excerpt = excerpt[:max_chars]
            entry = {"report": fname, "title": title, "excerpt": excerpt}
            tok = estimate_tokens(entry)
            if tok <= budget_left:
                out.append(entry)
                budget_left -= tok
            else:
                break

        res: dict[str, Any] = {
            "accession": self.accession,
            "period_end": self.period_end,
            "disclosures": out,
            "structured_facts": compact_facts,
        }
        self.tool_tokens_used += estimate_tokens(res)
        return res

    def get_financial_facts(self, concept_filter: str = "") -> dict[str, Any]:
        """Return ranked, compact EvidenceItem references preserving related groups within token budget."""
        remaining = self.remaining_tool_tokens
        if remaining <= 40:
            return {"accession": self.accession, "period_end": self.period_end, "facts": [], "budget_exhausted": True}

        groups = rank_evidence_items(
            self.evidence,
            query=concept_filter,
            metric=self.metric,
            quarter=self.quarter,
            record=self.record,
        )
        envelope_tokens = estimate_tokens({"accession": self.accession, "period_end": self.period_end, "facts": [], "truncated": False})
        fact_budget = max(0, remaining - envelope_tokens)
        compact_facts, truncated, _ = select_evidence_within_budget(groups, fact_budget)
        res: dict[str, Any] = {"accession": self.accession, "period_end": self.period_end, "facts": compact_facts}
        if truncated:
            res["truncated"] = True
        self.tool_tokens_used += estimate_tokens(res)
        return res


_TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "search_filing_disclosures",
            "description": "Search the current SEC filing's disclosures and note tables (e.g., 'maturities borrowings', 'debt', 'cash flows').",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Keywords to match disclosure titles."}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_financial_facts",
            "description": "Retrieve parsed XBRL financial facts and evidence_ids for the current filing and period.",
            "parameters": {
                "type": "object",
                "properties": {"concept_filter": {"type": "string", "description": "Optional substring filter on concept or label."}},
            },
        },
    },
]


def _trim_messages_to_budget(messages: list[dict[str, Any]], token_budget: int) -> list[dict[str, Any]]:
    """Compact older tool results if conversation messages exceed token_budget."""
    trimmed = [dict(m) for m in messages]
    if estimate_tokens(trimmed) <= token_budget:
        return trimmed
    for idx, msg in enumerate(trimmed):
        if msg.get("role") == "tool" and idx < len(trimmed) - 1:
            msg["content"] = json.dumps({"truncated": True})
            if estimate_tokens(trimmed) <= token_budget:
                return trimmed
    # If still over budget, truncate the last tool message content
    for msg in reversed(trimmed):
        if msg.get("role") == "tool":
            max_chars = max(80, token_budget * 2)
            content = str(msg.get("content", ""))
            if len(content) > max_chars:
                msg["content"] = content[:max_chars]
            break
    return trimmed


def _compact_gathered_evidence(gathered: list[dict[str, Any]], budget: int, drop_disclosures: bool = False) -> list[dict[str, Any]]:
    """Reduce gathered tool evidence to fit within budget while preserving top-ranked facts."""
    out: list[dict[str, Any]] = []
    used = 2
    for entry in gathered:
        if drop_disclosures and "disclosures" in entry:
            continue
        item = dict(entry)
        if "facts" in item and isinstance(item["facts"], list):
            kept = []
            for f in item["facts"]:
                t = estimate_tokens(f)
                if used + t <= budget:
                    kept.append(f)
                    used += t
                else:
                    break
            item["facts"] = kept
            if kept:
                out.append(item)
        elif "disclosures" in item and isinstance(item["disclosures"], list):
            tok = estimate_tokens(item)
            if used + tok <= budget:
                out.append(item)
                used += tok
        elif used + estimate_tokens(item) <= budget:
            out.append(item)
            used += estimate_tokens(item)
    return out


def investigate_with_tools(
    accession: str,
    period_end: str,
    metric: MetricName,
    toolbox: SecFilingToolbox,
    quarter: int = 4,
    model: str | None = None,
    api_key: str | None = None,
    max_tool_iters: int = 4,
    api_max_retries: int = 3,
    tool_token_budget: int | None = None,
    prompt_token_budget: int | None = None,
    pre_fetch: bool = False,
) -> GroqInvestigationOutcome:
    """Run bounded read-only tool loop with token budgets and 413/429 safeguards, then final structured-output + verify_proposal."""
    if toolbox.accession != accession or toolbox.period_end != period_end:
        return GroqInvestigationOutcome(
            model=model or DEFAULT_GROQ_MODEL,
            error="toolbox scope mismatch with target accession/period_end",
        )

    t_budget, p_budget = get_token_budgets(tool_token_budget=tool_token_budget, prompt_token_budget=prompt_token_budget)
    toolbox.metric = metric
    toolbox.quarter = quarter
    if tool_token_budget is not None:
        toolbox.tool_token_budget = t_budget

    resolved_key, env_model = load_groq_config() if api_key is None else (api_key, os.environ.get("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL)
    chosen_model = model or env_model
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "You are a financial data exception investigator. Use the read-only tools to inspect "
                "the filing's parsed XBRL facts and note disclosures before concluding. "
                "Only propose a value if consolidated carrying-value evidence reconciles."
            ),
        },
        {
            "role": "user",
            "content": json.dumps({
                "accession": accession,
                "period_end": period_end,
                "metric": metric,
                "scope": "consolidated",
                "units": "USD_M",
            }),
        },
    ]

    t0 = time.perf_counter()
    prompt_tok = comp_tok = total_tok = 0
    tool_trace: list[dict[str, Any]] = []
    gathered_evidence: list[dict[str, Any]] = []

    if pre_fetch:
        half_budget = max(400, t_budget // 2)
        toolbox.tool_token_budget = half_budget
        toolbox.tool_tokens_used = 0
        fact_query = ""
        pre_facts = toolbox.get_financial_facts(fact_query)
        gathered_evidence.append(pre_facts)
        tool_trace.append({"tool": "prefetch:get_financial_facts", "args": {"concept_filter": fact_query}})

        toolbox.tool_token_budget = half_budget
        toolbox.tool_tokens_used = 0
        disc_query = "balance sheet debt borrowings maturity" if metric == "current_debt_usd_m" else "cash flow capital expenditures property equipment"
        try:
            pre_disc = toolbox.search_filing_disclosures(disc_query)
            gathered_evidence.append(pre_disc)
            tool_trace.append({"tool": "prefetch:search_filing_disclosures", "args": {"query": disc_query}})
        except Exception:
            pass
        toolbox.tool_token_budget = t_budget

    for _ in range(max_tool_iters):
        def _build_loop_payload(level: int) -> dict[str, Any]:
            scale = [1.0, 0.5, 0.25, 0.12][min(level, 3)]
            msgs = _trim_messages_to_budget(messages, max(200, int(p_budget * scale)))
            return {
                "model": chosen_model,
                "temperature": 0,
                "max_tokens": 512,
                "tools": _TOOL_SPECS,
                "tool_choice": "auto",
                "messages": msgs,
            }

        try:
            raw = _post_with_413_reduction(_build_loop_payload, resolved_key, max_retries=api_max_retries)
        except Exception as exc:
            return GroqInvestigationOutcome(
                model=chosen_model, tool_trace=tool_trace,
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                prompt_tokens=prompt_tok, completion_tokens=comp_tok, total_tokens=total_tok,
                error=str(exc),
                retry_after=getattr(exc, "retry_after", None),
            )
        usage = raw.get("usage", {})
        prompt_tok += usage.get("prompt_tokens", 0)
        comp_tok += usage.get("completion_tokens", 0)
        total_tok += usage.get("total_tokens", 0)
        msg = raw.get("choices", [{}])[0].get("message", {})
        messages.append(msg)
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            break
        for tc in tool_calls:
            fn = tc.get("function", {})
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = None
            if not isinstance(args, dict):
                res = {"error": f"invalid tool arguments for {name}"}
            elif name == "search_filing_disclosures":
                q = args.get("query", "")
                res = toolbox.search_filing_disclosures(q) if isinstance(q, str) else {"error": "query must be a string"}
            elif name == "get_financial_facts":
                cf = args.get("concept_filter", "")
                res = toolbox.get_financial_facts(cf) if isinstance(cf, str) else {"error": "concept_filter must be a string"}
            else:
                res = {"error": f"unauthorized tool: {name}"}
            tool_trace.append({"tool": name, "args": args})
            gathered_evidence.append(res)
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": json.dumps(res)})
        time.sleep(1.5)

    # Separate final structured-output request with token budget & 413 reduction
    final_sys = (
        "Output ONLY valid JSON matching InvestigationProposal. Cite only exact evidence_id values from "
        "get_financial_facts. Return status='insufficient_evidence' and proposed_value=null if consolidated "
        "carrying-value current debt is not established."
    )
    schema = InvestigationProposal.model_json_schema()
    final_overhead = estimate_tokens(final_sys) + estimate_tokens(schema) + 100

    def _build_final_payload(level: int) -> dict[str, Any]:
        scale = [1.0, 0.5, 0.25, 0.12][min(level, 3)]
        ev_budget = max(64, int((p_budget - final_overhead) * scale))
        compact_gathered = _compact_gathered_evidence(gathered_evidence, ev_budget, drop_disclosures=(level >= 1))
        final_prompt = {
            "target": {"accession": accession, "period_end": period_end, "metric": metric, "scope": "consolidated", "units": "USD_M"},
            "gathered_tool_evidence": compact_gathered,
            "required_schema": schema,
        }
        return {
            "model": chosen_model,
            "temperature": 0,
            "max_tokens": 512,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": final_sys},
                {"role": "user", "content": json.dumps(final_prompt)},
            ],
        }

    try:
        final_raw = _post_with_413_reduction(_build_final_payload, resolved_key, max_retries=api_max_retries)
    except Exception as exc:
        return GroqInvestigationOutcome(
            model=chosen_model, tool_trace=tool_trace,
            latency_ms=round((time.perf_counter() - t0) * 1000, 1),
            prompt_tokens=prompt_tok, completion_tokens=comp_tok, total_tokens=total_tok,
            error=str(exc),
            retry_after=getattr(exc, "retry_after", None),
        )

    f_usage = final_raw.get("usage", {})
    prompt_tok += f_usage.get("prompt_tokens", 0)
    comp_tok += f_usage.get("completion_tokens", 0)
    total_tok += f_usage.get("total_tokens", 0)
    latency_ms = round((time.perf_counter() - t0) * 1000, 1)
    content = final_raw.get("choices", [{}])[0].get("message", {}).get("content", "")
    try:
        proposal = InvestigationProposal.model_validate_json(content)
    except (ValidationError, ValueError) as exc:
        return GroqInvestigationOutcome(
            model=chosen_model, tool_trace=tool_trace, latency_ms=latency_ms,
            prompt_tokens=prompt_tok, completion_tokens=comp_tok, total_tokens=total_tok,
            error=f"Invalid InvestigationProposal JSON: {exc}",
        )

    verification = verify_proposal(proposal, toolbox.evidence, toolbox.record, quarter=quarter, disclosure_facts=toolbox.disclosure_facts)
    return GroqInvestigationOutcome(
        model=chosen_model,
        proposal=proposal,
        verification=verification,
        tool_trace=tool_trace,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tok,
        completion_tokens=comp_tok,
        total_tokens=total_tok,
    )
