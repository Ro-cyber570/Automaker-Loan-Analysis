"""Isolated Dagster orchestration for FilingSignal exception investigation."""

from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from typing import Any

from dagster import (
    Backoff,
    Config,
    Definitions,
    FilesystemIOManager,
    In,
    OpExecutionContext,
    Out,
    Output,
    RetryPolicy,
    job,
    op,
)

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sector_financials as sf
from ai_investigation_prototype import (
    EvidenceItem,
    InvestigationProposal,
    SecFilingToolbox,
    _load_sec_user_agent,
    _parse_xbrl_instance_facts,
    build_deterministic_partial_resolution,
    build_evidence_from_record,
    investigate_with_tools,
    verify_proposal,
)
from exception_persistence import apply_migrations, persist_investigation_outcome

REPO_ROOT = SCRIPTS_DIR.parent
DEFAULT_IO_DIR = REPO_ROOT / ".dagster_io"
USD_MILLION = Decimal("1000000")
TRANSIENT_RETRY = RetryPolicy(max_retries=2, delay=1, backoff=Backoff.EXPONENTIAL)


class RateLimitDeferredError(RuntimeError):
    """Raised when AI investigation must defer due to provider rate-limit cooldown."""

    def __init__(self, message: str, retry_after: float) -> None:
        self.retry_after = max(0.0, float(retry_after))
        super().__init__(f"RATE_LIMIT_DEFERRED:{self.retry_after}:{message}")


class ExceptionConfig(Config):
    """Configuration for a single FilingSignal exception investigation run."""

    cik: str = "0000037996"
    accession: str = "0000037996-26-000086"
    period_end: str = "2026-03-31"
    metric: str = "current_debt_usd_m"
    quarter: int = 1
    fsds_dir: str = (
        str(REPO_ROOT.parents[1] / "FilingSignal-Debug-8fe1ad7" / "sector-march-reconstruction")
        if len(REPO_ROOT.parents) > 1
        else ""
    )
    record_json: str = ""
    mock_ai_response_json: str = ""
    persistence_dsn: str = ""
    filing_version_id: int | None = None
    source_run_id: int | None = None
    output_dir: str = str(DEFAULT_IO_DIR / "outcomes")
    ai_cooldown_seconds: float = 0.0


@op
def load_exception_target(context: OpExecutionContext, config: ExceptionConfig) -> dict[str, Any]:
    """Load exception and filing identifiers from run configuration."""
    target = {
        "cik": config.cik.zfill(10),
        "accession": config.accession,
        "period_end": config.period_end,
        "metric": config.metric,
        "quarter": config.quarter,
        "fsds_dir": config.fsds_dir,
        "record_json": config.record_json,
        "mock_ai_response_json": config.mock_ai_response_json,
        "persistence_dsn": config.persistence_dsn,
        "filing_version_id": config.filing_version_id,
        "source_run_id": config.source_run_id,
        "output_dir": config.output_dir,
        "ai_cooldown_seconds": config.ai_cooldown_seconds,
    }
    context.log.info(f"Loaded target {target['accession']} ({target['metric']} @ {target['period_end']})")
    return target


def _build_record_from_sec_companyfacts(cik: str, accession: str, period_end: str) -> dict[str, Any]:
    """Fetch live SEC companyfacts JSON and construct a filing record for build_evidence_from_record."""
    norm_cik = cik.zfill(10)
    agent = _load_sec_user_agent()
    raw = sf.fetch(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{norm_cik}.json", agent)
    payload = json.loads(raw.decode("utf-8"))
    all_ns = payload.get("facts", {})
    lines: list[dict[str, Any]] = []
    facts: dict[str, list[str]] = {}
    for ns_name, ns_tags in all_ns.items():
        if ns_name == "dei" or not isinstance(ns_tags, dict):
            continue
        ver_label = "us-gaap/2025" if ns_name == "us-gaap" else f"{ns_name}/2025"
        for tag, meta in ns_tags.items():
            usd_items = meta.get("units", {}).get("USD", [])
            label = meta.get("label") or tag
            matched_qtrs: set[int] = set()
            for item in usd_items:
                if item.get("accn") != accession or item.get("end") != period_end:
                    continue
                val = item.get("val")
                if val is None:
                    continue
                qtrs = 0 if not item.get("start") else (
                    4 if item.get("form") == "10-K" else 1
                )
                if item.get("start") and item.get("end"):
                    try:
                        from datetime import date
                        days = (date.fromisoformat(item["end"]) - date.fromisoformat(item["start"])).days
                        qtrs = max(1, min(4, round(days / 90)))
                    except ValueError:
                        pass
                key = f"{tag}|{ver_label}|{qtrs}"
                facts.setdefault(key, []).append(str(val))
                matched_qtrs.add(qtrs)
            if matched_qtrs:
                stmt = "BS" if 0 in matched_qtrs else ("CF" if tag.startswith(("Payments", "NetCash", "Depreciation")) else "IS")
                lines.append({
                    "stmt": stmt,
                    "tag": tag,
                    "version": ver_label,
                    "plabel": label,
                    "report": "1",
                    "line": str(len(lines) + 1),
                })
    scoped_facts: dict[str, list[str]] = {}
    debt_components: dict[str, dict[str, list[str]]] = {}
    cal_liabilities_current: list[dict[str, str]] = []
    try:
        import re
        import xml.etree.ElementTree as ET
        base_rec = {
            "cik": norm_cik,
            "adsh": accession,
            "period": period_end.replace("-", ""),
            "name": payload.get("entityName") or f"CIK {norm_cik}",
            "lines": lines,
            "facts": facts,
            "scoped_facts": {},
        }
        tb = SecFilingToolbox(record=base_rec, metric="current_debt_usd_m", quarter=1, source_ref="sec_edgar")
        idx_json = json.loads(tb._fetch_text("index.json"))
        dir_items = idx_json.get("directory", {}).get("item", [])
        htm_xml_name = next(
            (item["name"] for item in dir_items if str(item.get("name", "")).endswith("_htm.xml")),
            "",
        )
        cal_xml_name = next(
            (item["name"] for item in dir_items if str(item.get("name", "")).endswith("_cal.xml")),
            "",
        )
        if cal_xml_name:
            cal_root = ET.fromstring(tb._fetch_text(cal_xml_name))
            seen_cal: set[str] = set()
            for el in cal_root.iter():
                if el.tag.endswith("calculationArc"):
                    frm = el.attrib.get("{http://www.w3.org/1999/xlink}from", "")
                    to = el.attrib.get("{http://www.w3.org/1999/xlink}to", "")
                    w = el.attrib.get("weight", "1")
                    if "LiabilitiesCurrent" in frm and "LiabilitiesAnd" not in frm:
                        parts = to.split("_")
                        child_tag = next((p for p in parts if p[:1].isupper() and len(p) > 3), to)
                        if child_tag not in seen_cal:
                            seen_cal.add(child_tag)
                            cal_liabilities_current.append({"tag": child_tag, "weight": w})
        if htm_xml_name:
            xml_text = tb._fetch_text(htm_xml_name)
            for df in _parse_xbrl_instance_facts(xml_text, accession, norm_cik, "sec_edgar", htm_xml_name):
                if df.value is None or df.unit != "USD" or not df.period.endswith(period_end):
                    continue
                qtrs = 0 if ".." not in df.period else 1
                if not df.dimensions:
                    if f"{df.concept}|us-gaap/2025|{qtrs}" not in facts:
                        ckey = f"{df.concept}|custom/2025|{qtrs}"
                        cvals = facts.setdefault(ckey, [])
                        if str(df.value) not in cvals:
                            cvals.append(str(df.value))
                    continue
                m_seg = re.fullmatch(r"StatementBusinessSegmentsAxis=([A-Za-z0-9_]+)Member;", df.dimensions)
                dkey = (
                    f"BusinessSegments={m_seg.group(1)};ConsolidationItems=OperatingSegments;"
                    if m_seg
                    else df.dimensions
                )
                skey = f"{df.concept}|us-gaap/2025|{qtrs}|{dkey}"
                vals = scoped_facts.setdefault(skey, [])
                if str(df.value) not in vals:
                    vals.append(str(df.value))
                if df.concept == "DebtCurrent" and qtrs == 0:
                    dc_vals = debt_components.setdefault("us-gaap/2025", {}).setdefault(dkey, [])
                    if str(df.value) not in dc_vals:
                        dc_vals.append(str(df.value))
                if not any(l["tag"] == df.concept for l in lines) and (
                    f"{df.concept}|us-gaap/2025|{qtrs}" in facts or df.concept == "DebtCurrent"
                ):
                    lines.append({
                        "stmt": "BS" if qtrs == 0 else "IS",
                        "tag": df.concept,
                        "version": "us-gaap/2025",
                        "plabel": df.row_label or df.concept,
                        "report": "1",
                        "line": str(len(lines) + 1),
                    })
    except Exception:
        pass
    return {
        "cik": norm_cik,
        "adsh": accession,
        "period": period_end.replace("-", ""),
        "name": payload.get("entityName") or f"CIK {norm_cik}",
        "lines": lines,
        "facts": facts,
        "scoped_facts": scoped_facts,
        "debt_components": debt_components,
        "cal_liabilities_current": cal_liabilities_current,
    }


def _build_record_from_db(target: dict[str, Any]) -> dict[str, Any]:
    """Build a minimal filing record from local PostgreSQL facts when live SEC fetch is disabled or offline."""
    dsn = (target.get("persistence_dsn") or "").strip()
    record: dict[str, Any] = {
        "adsh": target["accession"],
        "cik": target["cik"],
        "period": target["period_end"],
        "name": f"CIK {target['cik']}",
        "lines": [],
        "facts": {},
        "scoped_facts": {},
        "debt_components": {},
        "cal_liabilities_current": [],
    }
    if not dsn:
        return record
    try:
        with _connect_db(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT company, cash_usd_m, current_debt_usd_m, capex_ytd_usd_m,
                           cash_source_tag, debt_source_tags, capex_source_tag
                      FROM public.company_quarterly_facts
                     WHERE cik = %s AND accession = %s
                     LIMIT 1
                    """,
                    (target["cik"], target["accession"]),
                )
                row = cur.fetchone()
        if row:
            company, cash_m, debt_m, capex_m, cash_tag, debt_tags, capex_tag = row
            record["name"] = company or record["name"]
            if cash_m is not None and cash_tag:
                record["facts"][f"{cash_tag}:0"] = [float(cash_m) * USD_MILLION]
            if debt_m is not None and debt_tags:
                first_tag = str(debt_tags).split("+")[0].strip()
                if first_tag:
                    record["facts"][f"{first_tag}:0"] = [float(debt_m) * USD_MILLION]
            if capex_m is not None and capex_tag:
                qtrs = 4 if int(target.get("quarter") or 1) == 4 else int(target.get("quarter") or 1)
                record["facts"][f"{capex_tag}:{qtrs}"] = [float(capex_m) * USD_MILLION]
    except Exception:
        pass
    return record


@op(retry_policy=TRANSIENT_RETRY)
def retrieve_trusted_evidence(context: OpExecutionContext, target: dict[str, Any]) -> dict[str, Any]:
    """Retrieve parsed SEC facts via sector_financials or live SEC companyfacts and build trusted EvidenceItems."""
    if target["record_json"]:
        record = json.loads(target["record_json"])
        source_ref = "fixture_record"
    else:
        fsds_dir_str = (target.get("fsds_dir") or "").strip()
        fsds_path = Path(fsds_dir_str) if fsds_dir_str else None
        record = None
        source_ref = ""
        if fsds_path is not None and fsds_path.exists() and (fsds_path / "sub.txt").exists():
            year = int(target["period_end"][:4])
            settings = {"sic_codes": {"3711", "2834", "2911"}, "start_year": year - 1, "end_year": year}
            matches = [r for r in sf.read_quarter(fsds_path, settings) if r["adsh"] == target["accession"]]
            if matches:
                record = matches[0]
                source_ref = fsds_path.name
        if record is None:
            if os.environ.get("FILINGSIGNAL_LIVE_SEC", "1") == "1":
                try:
                    record = _build_record_from_sec_companyfacts(
                        target["cik"], target["accession"], target["period_end"]
                    )
                    source_ref = "sec_companyfacts"
                except Exception as exc:
                    if os.environ.get("FILINGSIGNAL_DEMO_MODE") != "1":
                        raise
                    context.log.warning(f"Live SEC fetch unavailable ({exc}); using local DB fallback")
                    record = _build_record_from_db(target)
                    source_ref = "local_db_snapshot"
            else:
                record = _build_record_from_db(target)
                source_ref = "local_db_snapshot"

    evidence = build_evidence_from_record(record, source_ref=source_ref)
    context.log.info(f"Built {len(evidence)} trusted EvidenceItems from {source_ref}")
    return {
        "target": target,
        "record": record,
        "evidence": {eid: item.model_dump(mode="json") for eid, item in evidence.items()},
    }


@op(out={"resolved": Out(is_required=False), "unresolved": Out(is_required=False)})
def attempt_deterministic_resolution(context: OpExecutionContext, bundle: dict[str, Any]):
    """Run existing deterministic reconciliation; route to AI only when unresolved."""
    target = bundle["target"]
    record = bundle["record"]
    if target["metric"] == "current_debt_usd_m":
        raw_val, tags_str, basis, _, _, issue = sf.resolve_current_debt(record)
    else:
        raw_val, tags_str, basis = sf.resolve_capex_ytd(record, target["quarter"])
        issue = "" if raw_val is not None else "no verified PP&E CapEx total"

    if raw_val is not None:
        value_m = str(raw_val / USD_MILLION)
        context.log.info(f"Deterministic resolution succeeded: {value_m} USD_M ({basis}); skipping AI")
        yield Output(
            {
                "path": "deterministic",
                "bundle": bundle,
                "value_usd_m": value_m,
                "basis": basis,
                "tags": tags_str,
            },
            output_name="resolved",
        )
    else:
        context.log.info(f"Deterministic resolution failed ({issue}); routing to AI branch")
        yield Output({"path": "ai", "bundle": bundle, "issue": issue}, output_name="unresolved")


@op(retry_policy=TRANSIENT_RETRY)
def call_ai_investigation(context: OpExecutionContext, unresolved_ctx: dict[str, Any]) -> dict[str, Any]:
    """Invoke AI investigation only when deterministic resolution fails (single API retry layer)."""
    bundle = unresolved_ctx["bundle"]
    target = bundle["target"]
    record = bundle["record"]
    evidence = {eid: EvidenceItem.model_validate(raw) for eid, raw in bundle["evidence"].items()}

    if target["mock_ai_response_json"]:
        proposal = InvestigationProposal.model_validate_json(target["mock_ai_response_json"])
        verification = verify_proposal(proposal, evidence, record, quarter=target["quarter"])
        if verification.decision == "abstain":
            partial = build_deterministic_partial_resolution(record, target["metric"], evidence)
            if partial is not None:
                proposal = proposal.model_copy(update={
                    "status": "partial_resolution",
                    "proposed_value": None,
                    "partial_resolution": partial,
                    "evidence_ids": proposal.evidence_ids or [k for k in evidence if evidence[k].value is not None][:2],
                })
                verification = verify_proposal(proposal, evidence, record, quarter=target["quarter"])
        return {
            "path": "ai_mocked",
            "bundle": bundle,
            "proposal": proposal.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
            "tool_trace": [],
            "total_tokens": 0,
        }

    cooldown_secs = float(target.get("ai_cooldown_seconds") or 0.0)
    if cooldown_secs > 0:
        raise RateLimitDeferredError("Groq provider cooldown active", cooldown_secs)

    if os.environ.get("FILINGSIGNAL_DEMO_MODE") == "1" and not os.environ.get("GROQ_API_KEY", "").strip():
        partial = build_deterministic_partial_resolution(record, target["metric"], evidence)
        ev_ids = [k for k in evidence if evidence[k].value is not None][:2]
        if partial is not None:
            proposal = InvestigationProposal(
                accession=target["accession"],
                period_end=target["period_end"],
                metric=target["metric"],
                status="partial_resolution",
                proposed_value=None,
                partial_resolution=partial,
                evidence_ids=ev_ids,
                reconciliation_basis="groq_disabled_deterministic_partial",
                explanation="GROQ_API_KEY is not configured; generated deterministic partial resolution in demo mode.",
            )
        else:
            proposal = InvestigationProposal(
                accession=target["accession"],
                period_end=target["period_end"],
                metric=target["metric"],
                status="insufficient_evidence",
                proposed_value=None,
                evidence_ids=ev_ids,
                reconciliation_basis="groq_disabled_demo_mode",
                explanation="GROQ_API_KEY is not configured; AI investigation skipped in deterministic-only demo mode.",
            )
        verification = verify_proposal(proposal, evidence, record, quarter=target["quarter"])
        return {
            "path": "ai_disabled_demo",
            "bundle": bundle,
            "proposal": proposal.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
            "tool_trace": [],
            "total_tokens": 0,
        }

    toolbox = SecFilingToolbox(record, source_ref="sec_edgar_live")
    # Pass api_max_retries=1 so Dagster's RetryPolicy is the single retry layer (no retry multiplication).
    out = investigate_with_tools(
        accession=target["accession"],
        period_end=target["period_end"],
        metric=target["metric"],
        toolbox=toolbox,
        quarter=target["quarter"],
        max_tool_iters=0,
        api_max_retries=1,
        tool_token_budget=2000,
        prompt_token_budget=2800,
        pre_fetch=True,
    )
    if out.error:
        if out.retry_after is not None or "HTTP 429" in out.error:
            raise RateLimitDeferredError(out.error, out.retry_after if out.retry_after is not None else 60.0)
        raise RuntimeError(out.error)
    if out.verification and out.verification.decision == "abstain" and out.proposal is not None:
        partial = build_deterministic_partial_resolution(record, target["metric"], toolbox.evidence, toolbox.disclosure_facts)
        if partial is not None:
            upd_prop = out.proposal.model_copy(update={
                "status": "partial_resolution",
                "proposed_value": None,
                "partial_resolution": partial,
                "evidence_ids": out.proposal.evidence_ids or [k for k in toolbox.evidence if toolbox.evidence[k].value is not None][:2],
            })
            out.proposal = upd_prop
            out.verification = verify_proposal(upd_prop, toolbox.evidence, record, quarter=target["quarter"], disclosure_facts=toolbox.disclosure_facts)
    return {
        "path": "ai_live",
        "bundle": bundle,
        "proposal": out.proposal.model_dump(mode="json") if out.proposal else None,
        "verification": out.verification.model_dump(mode="json") if out.verification else None,
        "tool_trace": out.tool_trace,
        "total_tokens": out.total_tokens,
        "disclosure_facts": {fid: f.model_dump(mode="json") for fid, f in toolbox.disclosure_facts.items()},
        "error": out.error,
    }


def _connect_db(dsn: str):
    import psycopg
    return psycopg.connect(dsn)


@op(ins={"outcomes": In(list)})
def verify_and_record_outcome(context: OpExecutionContext, outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify final outcome and persist locally (never writes to production Neon DB)."""
    item = outcomes[0]
    target = item["bundle"]["target"]
    if item["path"] == "deterministic":
        det_rule_id = "CD-SUM-002" if (target["metric"] == "current_debt_usd_m" and ("+" in item["tags"] or "[" in item["tags"])) else (
            "CD-DIRECT-001" if target["metric"] == "current_debt_usd_m" else "CAPEX-DIRECT-001"
        )
        summary = {
            "accession": target["accession"],
            "period_end": target["period_end"],
            "metric": target["metric"],
            "resolution_path": "deterministic_only",
            "ai_skipped": True,
            "final_decision": "accept_deterministic",
            "value_usd_m": item["value_usd_m"],
            "basis": item["basis"],
            "verification": {
                "decision": "accept_deterministic",
                "reconciliation_basis": item["basis"],
                "rule_id": det_rule_id,
                "rule_version": "1.0.0",
                "calculation_trace": {
                    "rule_id": det_rule_id,
                    "rule_version": "1.0.0",
                    "measurement_basis": item["basis"],
                    "calculation_breakdown": f"{item['tags']} -> {item['value_usd_m']} USD_M",
                    "inputs": [{"concept": item["tags"], "relevance": f"Deterministic XBRL {item['basis']}"}],
                    "limitations": ["Scoped to USD-only consolidated primary-statement/partitioned XBRL facts."],
                },
            },
        }
    else:
        ver = item.get("verification") or {}
        summary = {
            "accession": target["accession"],
            "period_end": target["period_end"],
            "metric": target["metric"],
            "resolution_path": item["path"],
            "ai_skipped": False,
            "final_decision": ver.get("decision", "error"),
            "value_usd_m": ver.get("verified_value_usd_m"),
            "proposal": item.get("proposal"),
            "verification": ver,
            "tool_trace": item.get("tool_trace", []),
            "total_tokens": item.get("total_tokens", 0),
            "disclosure_facts": item.get("disclosure_facts", {}),
        }

    out_dir = Path(target["output_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{target['accession']}_{target['metric']}.json"
    out_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    context.log.info(f"Recorded local outcome to {out_file}")

    if target.get("persistence_dsn"):
        with _connect_db(target["persistence_dsn"]) as conn:
            apply_migrations(conn)
            db_res = persist_investigation_outcome(
                conn,
                summary,
                item["bundle"]["evidence"],
                disclosure_facts=item.get("disclosure_facts"),
                cik=target["cik"],
                fiscal_year=int(target["period_end"][:4]),
                fiscal_quarter=target["quarter"],
                filing_version_id=target.get("filing_version_id"),
                source_run_id=target.get("source_run_id"),
                auto_publish=True,
            )
            summary["persistence"] = db_res
            context.log.info(f"Persisted exception workflow row: {db_res}")

    return summary


@job
def investigate_exception_job():
    target = load_exception_target()
    bundle = retrieve_trusted_evidence(target)
    resolved, unresolved = attempt_deterministic_resolution(bundle)
    ai_outcome = call_ai_investigation(unresolved)
    verify_and_record_outcome([resolved, ai_outcome])


# Queue-driven variant with Dagster-level retries disabled (queue owns the <=3 attempt budget).
@op
def retrieve_trusted_evidence_no_retry(context: OpExecutionContext, target: dict[str, Any]) -> dict[str, Any]:
    return retrieve_trusted_evidence.compute_fn.decorated_fn(context, target)


@op
def call_ai_investigation_no_retry(context: OpExecutionContext, unresolved_ctx: dict[str, Any]) -> dict[str, Any]:
    return call_ai_investigation.compute_fn.decorated_fn(context, unresolved_ctx)


@job
def investigate_queued_job():
    target = load_exception_target()
    bundle = retrieve_trusted_evidence_no_retry(target)
    resolved, unresolved = attempt_deterministic_resolution(bundle)
    ai_outcome = call_ai_investigation_no_retry(unresolved)
    verify_and_record_outcome([resolved, ai_outcome])


defs = Definitions(
    jobs=[investigate_exception_job, investigate_queued_job],
    resources={"io_manager": FilesystemIOManager(base_dir=str(DEFAULT_IO_DIR))},
)
