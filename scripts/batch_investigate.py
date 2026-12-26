"""Scaled, resumable, quota-aware batch investigation runner for FilingSignal."""

from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import psycopg
import ai_investigation_prototype as aip
import dagster_investigation as di
import exception_persistence as ep
import ingest_company as ic
import investigation_queue as iq
import sec_client
import sector_financials as sf
import statement_xbrl as sx

USD_MILLION = Decimal("1000000")


def _load_companyfacts_cached(cik: str, *, user_agent: str, cache_dir: Path) -> dict[str, Any]:
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json"
    payload, _ = sec_client.fetch_json(url, user_agent=user_agent, cache_dir=cache_dir)
    return payload


def _ytd_usd_fact(us_gaap: dict[str, Any], tag: str, accession: str, period_end: str) -> Decimal | None:
    meta = us_gaap.get(tag)
    if not isinstance(meta, dict):
        return None
    for item in meta.get("units", {}).get("USD", []):
        if (
            item.get("accn") == accession
            and item.get("end") == period_end
            and item.get("start")
            and item.get("val") is not None
        ):
            try:
                return Decimal(str(item["val"]))
            except Exception:
                return None
    return None


def _build_record_from_payload(payload: dict[str, Any], cik: str, accession: str, period_end: str) -> dict[str, Any]:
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
                qtrs = 0 if not item.get("start") else (4 if item.get("form") == "10-K" else 1)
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
                stmt = "BS" if 0 in matched_qtrs else "CF"
                lines.append({"stmt": stmt, "tag": tag, "version": ver_label, "plabel": label})
    return {
        "cik": cik.zfill(10),
        "adsh": accession,
        "period": period_end.replace("-", ""),
        "lines": lines,
        "facts": facts,
        "scoped_facts": {},
    }


def _resolve_deterministic_for_exception(
    *,
    payload: dict[str, Any],
    record: dict[str, Any],
    cik: str,
    accession: str,
    period_end: str,
    quarter: int,
    metric: str,
    sector_profile: str,
) -> tuple[Decimal | None, str, str, str]:
    """Return (value_usd_m, tags_str, basis, rule_id) if deterministically verified."""
    us_gaap = payload.get("facts", {}).get("us-gaap", {})
    if metric == "current_debt_usd_m":
        raw_val, tags_str, basis, _, _, _ = sf.resolve_current_debt(record)
        if raw_val is not None:
            rule_id = "CD-SUM-002" if ("+" in tags_str or "[" in tags_str) else "CD-DIRECT-001"
            return raw_val / USD_MILLION, tags_str, basis, rule_id
        if us_gaap:
            raw_val, tags_str, basis, _ = ic._resolve_debt_companyfacts(us_gaap, accession, period_end)
            if raw_val is not None:
                rule_id = "CD-SUM-002" if "+" in tags_str else "CD-DIRECT-001"
                return Decimal(str(raw_val)) / USD_MILLION, tags_str, basis, rule_id
        return None, "", "", ""

    # capex_ytd_usd_m
    raw_val, tags_str, basis = sf.resolve_capex_ytd(record, quarter)
    if raw_val is not None and raw_val >= 0:
        return raw_val / USD_MILLION, tags_str, basis, "CAPEX-DIRECT-001"

    # Conservative REIT CapEx rule: unambiguous single real-estate CapEx concept when primary PP&E is absent
    if sector_profile == "reit" and us_gaap:
        imp = _ytd_usd_fact(us_gaap, "PaymentsForCapitalImprovements", accession, period_end)
        dev = _ytd_usd_fact(us_gaap, "PaymentsToDevelopRealEstateAssets", accession, period_end)
        if imp is not None and imp >= 0 and dev is None:
            return imp / USD_MILLION, "PaymentsForCapitalImprovements", "reit_capital_improvements", "CAPEX-REIT-001"
        if dev is not None and dev >= 0 and imp is None:
            return dev / USD_MILLION, "PaymentsToDevelopRealEstateAssets", "reit_development_capex", "CAPEX-REIT-001"

    return None, "", "", ""


def _filter_relevant_evidence(
    ev_dict: dict[str, dict[str, Any]],
    *,
    tags_str: str,
    metric: str,
) -> dict[str, dict[str, Any]]:
    """Keep cited and directly relevant debt/capex evidence items to avoid storing hundreds of unrelated tags."""
    cited = {t.strip() for t in tags_str.replace("+", ",").split(",") if t.strip()}
    kw = (
        ("debt", "borrowing", "commercialpaper", "notespayable", "liabilitiescurrent", "payable", "accrued", "lease")
        if metric == "current_debt_usd_m"
        else ("propertyplantandequipment", "productiveassets", "capitalimprovements", "developrealestate", "capex")
    )
    filtered = {}
    for eid, item in ev_dict.items():
        concept = str(item.get("concept", ""))
        cl = concept.lower()
        if concept in cited or any(k in cl for k in kw):
            filtered[eid] = item
    return filtered or dict(list(ev_dict.items())[:20])


def _build_det_summary(
    *,
    accession: str,
    period_end: str,
    metric: str,
    value_usd_m: Decimal,
    tags_str: str,
    basis: str,
    rule_id: str,
) -> dict[str, Any]:
    val_str = str(value_usd_m.quantize(Decimal("0.001")) if "." in str(value_usd_m) else value_usd_m)
    return {
        "accession": accession,
        "period_end": period_end,
        "metric": metric,
        "resolution_path": "deterministic_only",
        "ai_skipped": True,
        "final_decision": "accept_deterministic",
        "value_usd_m": val_str,
        "basis": basis,
        "verification": {
            "decision": "accept_deterministic",
            "reconciliation_basis": basis,
            "rule_id": rule_id,
            "rule_version": "1.1.0",
            "calculation_trace": {
                "rule_id": rule_id,
                "rule_version": "1.1.0",
                "measurement_basis": basis,
                "calculation_breakdown": f"{tags_str} -> {val_str} USD_M",
                "inputs": [{"concept": tags_str, "relevance": f"Deterministic XBRL {basis}"}],
                "limitations": ["Scoped to USD-only consolidated primary-statement/partitioned XBRL facts."],
            },
        },
    }


def auto_publish_verified_awaiting_resolutions(dsn: str) -> dict[str, Any]:
    """Verify and auto-publish awaiting_approval resolutions that pass verification & active-filing freshness."""
    published = 0
    rejected_stale = 0
    with psycopg.connect(dsn, sslmode="require") as conn:
        rows = conn.execute(
            """
            SELECT e.id, e.cik, e.accession, e.period_end::text, e.metric,
                   r.id, r.resolution_path, r.rule_id, r.verified_value_usd_m, r.reconciliation_basis,
                   (
                     EXISTS (SELECT 1 FROM public.company_filing_versions v WHERE v.cik = e.cik AND v.accession = e.accession)
                     OR EXISTS (SELECT 1 FROM public.company_quarterly_facts q WHERE q.cik = e.cik AND q.accession = e.accession)
                   ) AS is_active_filing
              FROM public.exceptions e
              JOIN public.resolutions r ON r.exception_id = e.id
             WHERE e.investigation_status = 'awaiting_approval'
             ORDER BY e.id
            """
        ).fetchall()
        for exc_id, cik, accn, pend, metric, res_id, res_path, rule_id, val_m, basis, is_active in rows:
            is_verified = (
                res_path in ("deterministic_only", "ai_verified", "ai_prioritized", "ai_live")
                and bool(rule_id)
                and val_m is not None
                and bool(basis)
            )
            if is_verified and is_active:
                conn.execute(
                    """
                    UPDATE public.resolutions
                       SET approval_status = 'approved',
                           reviewed_by = 'auto_publish_v2',
                           reviewed_at = now()
                     WHERE id = %s
                    """,
                    (res_id,),
                )
                conn.execute(
                    """
                    UPDATE public.exceptions
                       SET investigation_status = 'approved',
                           updated_at = now()
                     WHERE id = %s
                    """,
                    (exc_id,),
                )
                conn.execute(
                    """
                    INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
                    VALUES (%s, %s, 'resolution_auto_published', 'auto_publish_v2', %s::jsonb)
                    """,
                    (exc_id, res_id, json.dumps({"rule_id": rule_id, "basis": basis, "value_usd_m": str(val_m)})),
                )
                published += 1
            else:
                conn.execute(
                    """
                    UPDATE public.resolutions
                       SET approval_status = 'rejected',
                           reviewed_by = 'auto_publish_v2',
                           reviewed_at = now()
                     WHERE id = %s
                    """,
                    (res_id,),
                )
                conn.execute(
                    """
                    UPDATE public.exceptions
                       SET investigation_status = 'rejected',
                           updated_at = now()
                     WHERE id = %s
                    """,
                    (exc_id,),
                )
                rejected_stale += 1
        conn.commit()
    return {"checked": len(rows), "auto_published": published, "rejected_stale": rejected_stale}


def _snapshot_exception_counts(conn: Any) -> dict[str, int]:
    rows = conn.execute(
        "SELECT investigation_status, COUNT(*) FROM public.exceptions GROUP BY 1"
    ).fetchall()
    counts = {status: int(cnt) for status, cnt in rows}
    return {
        "total": sum(counts.values()),
        "approved": counts.get("approved", 0),
        "awaiting_approval": counts.get("awaiting_approval", 0),
        "partial_resolution": counts.get("partial_resolution", 0),
        "abstained": counts.get("abstained", 0),
        "rejected": counts.get("rejected", 0),
        "open": counts.get("open", 0),
    }


def run_deterministic_batch(
    dsn: str,
    *,
    user_agent: str,
    cache_dir: Path = sec_client.DEFAULT_CACHE_DIR,
    limit: int | None = None,
    ciks: list[str] | None = None,
) -> dict[str, Any]:
    """Execute resumable bulk deterministic investigations across open exceptions with 0 Groq calls."""
    started = time.monotonic()
    with psycopg.connect(dsn, sslmode="require") as conn:
        pre_counts = _snapshot_exception_counts(conn)
        params: list[Any] = []
        cik_clause = ""
        if ciks:
            cik_clause = "AND e.cik = ANY(%s::text[])"
            params.append([c.zfill(10) for c in ciks])
        limit_clause = f"LIMIT {int(limit)}" if limit is not None else ""
        open_rows = conn.execute(
            f"""
            SELECT e.id, e.cik, e.accession, e.fiscal_year, e.fiscal_quarter, e.period_end::text,
                   e.metric, e.filing_version_id, e.source_run_id,
                   COALESCE(r.sector_profile, 'non_sp500') AS sector_profile
              FROM public.exceptions e
              LEFT JOIN public.company_registry r ON r.cik = e.cik
             WHERE e.investigation_status = 'open'
               {cik_clause}
             ORDER BY e.cik, e.fiscal_year DESC, e.fiscal_quarter DESC
             {limit_clause}
            """,
            params,
        ).fetchall()

    by_cik: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for row in open_rows:
        by_cik[row[1]].append(row)

    investigated = 0
    newly_verified = 0
    unresolved_open = 0
    by_rule: dict[str, int] = defaultdict(int)
    errors = 0

    for cik, items in by_cik.items():
        try:
            payload = _load_companyfacts_cached(cik, user_agent=user_agent, cache_dir=cache_dir)
        except Exception:
            errors += len(items)
            continue

        record_cache: dict[tuple[str, str], dict[str, Any]] = {}
        with psycopg.connect(dsn, sslmode="require") as conn:
            for exc_id, _, accn, fy, fq, pend, metric, fv_id, run_id, sector in items:
                investigated += 1
                key = (accn, pend)
                if key not in record_cache:
                    record_cache[key] = _build_record_from_payload(payload, cik, accn, pend)
                record = record_cache[key]

                val_m, tags_str, basis, rule_id = _resolve_deterministic_for_exception(
                    payload=payload,
                    record=record,
                    cik=cik,
                    accession=accn,
                    period_end=pend,
                    quarter=int(fq or 4),
                    metric=metric,
                    sector_profile=sector,
                )
                if val_m is None:
                    unresolved_open += 1
                    continue

                evidence = di.build_evidence_from_record(record, source_ref="sec_companyfacts")
                ev_dict = _filter_relevant_evidence(
                    {eid: ev.model_dump(mode="json") for eid, ev in evidence.items()},
                    tags_str=tags_str,
                    metric=metric,
                )
                summary = _build_det_summary(
                    accession=accn,
                    period_end=pend,
                    metric=metric,
                    value_usd_m=val_m,
                    tags_str=tags_str,
                    basis=basis,
                    rule_id=rule_id,
                )
                ep.persist_investigation_outcome(
                    conn,
                    summary,
                    ev_dict,
                    cik=cik,
                    fiscal_year=int(fy) if fy else int(pend[:4]),
                    fiscal_quarter=int(fq) if fq else None,
                    filing_version_id=fv_id,
                    source_run_id=run_id,
                    actor="batch_deterministic_v2",
                    auto_publish=True,
                )
                newly_verified += 1
                by_rule[rule_id] += 1

    with psycopg.connect(dsn, sslmode="require") as conn:
        post_counts = _snapshot_exception_counts(conn)

    elapsed = round(time.monotonic() - started, 2)
    return {
        "mode": "deterministic",
        "groq_calls": 0,
        "token_consumption": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "total_distinct_exceptions_investigated": investigated,
        "newly_verified_figures": newly_verified,
        "unresolved_remaining_open": unresolved_open,
        "errors": errors,
        "by_rule": dict(by_rule),
        "pre_counts": pre_counts,
        "post_counts": post_counts,
        "processing_time_seconds": elapsed,
    }


def run_statement_aware_batch(
    dsn: str,
    *,
    user_agent: str,
    cache_dir: Path = sec_client.DEFAULT_CACHE_DIR,
    limit: int | None = None,
    ciks: list[str] | None = None,
) -> dict[str, Any]:
    """Execute resumable statement-aware recovery grouped by accession (0 Groq calls)."""
    started = time.monotonic()
    sec_stats = {"network_requests": 0, "cache_hits": 0}
    with psycopg.connect(dsn, sslmode="require") as conn:
        pre_counts = _snapshot_exception_counts(conn)
        params: list[Any] = []
        cik_clause = ""
        if ciks:
            cik_clause = "AND e.cik = ANY(%s::text[])"
            params.append([c.zfill(10) for c in ciks])
        limit_clause = f"LIMIT {int(limit)}" if limit is not None else ""
        open_rows = conn.execute(
            f"""
            SELECT e.id, e.cik, e.accession, e.fiscal_year, e.fiscal_quarter, e.period_end::text,
                   e.metric, e.filing_version_id, e.source_run_id,
                   COALESCE(r.sector_profile, 'non_sp500') AS sector_profile
              FROM public.exceptions e
              LEFT JOIN public.company_registry r ON r.cik = e.cik
             WHERE e.investigation_status = 'open'
               {cik_clause}
             ORDER BY COALESCE(e.fiscal_year, 0) DESC, COALESCE(e.fiscal_quarter, 0) DESC, e.cik, e.accession
             {limit_clause}
            """,
            params,
        ).fetchall()

    by_accn: dict[tuple[str, str], list[tuple[Any, ...]]] = defaultdict(list)
    for row in open_rows:
        by_accn[(row[1], row[2])].append(row)

    investigated = 0
    newly_verified = 0
    partial_findings = 0
    unresolved_open = 0
    by_rule: dict[str, int] = defaultdict(int)
    errors = 0

    with psycopg.connect(dsn, sslmode="require") as conn:
        for (cik, accn), items in by_accn.items():
            bundle = sx.fetch_filing_statement_bundle(
                cik, accn, user_agent=user_agent, cache_dir=cache_dir, stats=sec_stats
            )
            if bundle.fetch_error:
                errors += len(items)
                continue

            for exc_id, _, _, fy, fq, pend, metric, fv_id, run_id, sector in items:
                investigated += 1
                if metric == "current_debt_usd_m":
                    res = sx.verify_current_debt_from_statement(bundle, period_end=pend, sector_profile=sector)
                else:
                    res = sx.verify_capex_from_statement(bundle, period_end=pend, sector_profile=sector)

                status = res["status"]
                if status == "unresolved":
                    unresolved_open += 1
                    abstain_summary = {
                        "accession": accn,
                        "period_end": pend,
                        "metric": metric,
                        "resolution_path": "deterministic_only",
                        "ai_skipped": True,
                        "final_decision": "abstain",
                        "value_usd_m": None,
                        "proposal": {
                            "status": "abstain",
                            "scope": "consolidated",
                            "explanation": f"Evaluated statement hierarchy ({res.get('reason', 'unresolved')}); insufficient deterministic evidence.",
                        },
                        "verification": {
                            "decision": "abstain",
                            "reconciliation_basis": res.get("reason", "statement_hierarchy_unresolved"),
                            "rule_id": "STMT-EVAL-UNRESOLVED-001",
                            "rule_version": "1.1.0",
                            "reason": res.get("reason", "statement_hierarchy_unresolved"),
                        },
                    }
                    ep.persist_investigation_outcome(
                        conn,
                        abstain_summary,
                        {},
                        cik=cik,
                        fiscal_year=int(fy) if fy else int(pend[:4]),
                        fiscal_quarter=int(fq) if fq else None,
                        filing_version_id=fv_id,
                        source_run_id=run_id,
                        actor="batch_statement_xbrl_v1",
                        auto_publish=True,
                    )
                    by_rule["STMT-EVAL-UNRESOLVED-001"] += 1
                    continue

                rule_id = res["rule_id"]
                tags = res.get("tags", [])
                val_m = res.get("value_usd_m") if status == "verified" else res.get("alternative_value_usd_m")
                ev_dict = {}
                for idx_t, tag in enumerate(tags):
                    ev_dict[f"stmt_{idx_t}_{tag}"] = {
                        "evidence_id": f"stmt_{idx_t}_{tag}",
                        "cik": cik,
                        "accession": accn,
                        "concept": tag,
                        "value": str(val_m) if len(tags) == 1 and val_m is not None else None,
                        "unit": "USD_M",
                        "dimensions": "undimensioned",
                        "extraction_method": "xbrl_statement",
                        "period_end": pend,
                        "source_ref": f"{bundle.source_dir_url} ({res.get('role', '')})",
                    }

                if status == "verified":
                    summary = _build_det_summary(
                        accession=accn,
                        period_end=pend,
                        metric=metric,
                        value_usd_m=val_m,
                        tags_str="+".join(tags),
                        basis=res["basis"],
                        rule_id=rule_id,
                    )
                    summary["resolution_path"] = "deterministic_only"
                    summary["verification"]["calculation_trace"]["calculation_breakdown"] = res.get("breakdown", "")
                    summary["verification"]["calculation_trace"]["statement_role"] = res.get("role", "")
                    newly_verified += 1
                else:
                    summary = {
                        "accession": accn,
                        "period_end": pend,
                        "metric": metric,
                        "resolution_path": "deterministic_only",
                        "ai_skipped": True,
                        "final_decision": "partial_resolution",
                        "value_usd_m": None,
                        "proposal": {
                            "status": "partial_resolution",
                            "scope": "consolidated",
                            "partial_resolution": {
                                "alternative_value_usd_m": str(val_m),
                                "measurement_basis": res["basis"],
                                "calculation": res.get("breakdown", ""),
                                "assumptions": ["Alternative bundled expenditure; excluded from pure PP&E CapEx."],
                                "source_refs": [bundle.source_dir_url],
                                "uncertainty": "Includes non-PP&E acquisitions or real estate investments.",
                            },
                        },
                        "verification": {
                            "decision": "partial_resolution",
                            "reconciliation_basis": res["basis"],
                            "rule_id": rule_id,
                            "rule_version": "1.1.0",
                            "calculation_trace": {
                                "rule_id": rule_id,
                                "rule_version": "1.1.0",
                                "measurement_basis": res["basis"],
                                "calculation_breakdown": res.get("breakdown", ""),
                                "statement_role": res.get("role", ""),
                            },
                        },
                    }
                    partial_findings += 1

                ep.persist_investigation_outcome(
                    conn,
                    summary,
                    ev_dict,
                    cik=cik,
                    fiscal_year=int(fy) if fy else int(pend[:4]),
                    fiscal_quarter=int(fq) if fq else None,
                    filing_version_id=fv_id,
                    source_run_id=run_id,
                    actor="batch_statement_xbrl_v1",
                    auto_publish=True,
                )
                by_rule[rule_id] += 1

    pub_post = auto_publish_verified_awaiting_resolutions(dsn)
    with psycopg.connect(dsn, sslmode="require") as conn:
        post_counts = _snapshot_exception_counts(conn)

    elapsed = round(time.monotonic() - started, 2)
    return {
        "mode": "statement",
        "groq_calls": 0,
        "token_consumption": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "sec_stats": sec_stats,
        "total_distinct_exceptions_investigated": investigated,
        "newly_verified_figures": newly_verified,
        "partial_findings": partial_findings,
        "unresolved_remaining_open": unresolved_open,
        "errors": errors,
        "by_rule": dict(by_rule),
        "awaiting_approval_reconciliation": pub_post,
        "pre_counts": pre_counts,
        "post_counts": post_counts,
        "processing_time_seconds": elapsed,
    }


def run_statement_drain(
    dsn: str,
    *,
    user_agent: str,
    batch_size: int = 500,
    max_batches: int | None = None,
    checkpoint_file: Path | None = None,
    cache_dir: Path = sec_client.DEFAULT_CACHE_DIR,
) -> dict[str, Any]:
    """Drain all remaining open exceptions in resumable accession-grouped batches of batch_size."""
    started = time.monotonic()
    batch_num = 0
    totals = {
        "batches_completed": 0,
        "total_distinct_exceptions_investigated": 0,
        "newly_verified_figures": 0,
        "partial_findings": 0,
        "abstained_insufficient_evidence": 0,
        "errors": 0,
        "sec_network_requests": 0,
        "sec_cache_hits": 0,
    }
    with psycopg.connect(dsn, sslmode="require") as conn:
        initial_counts = _snapshot_exception_counts(conn)

    last_res = None
    while max_batches is None or batch_num < max_batches:
        batch_num += 1
        res = run_statement_aware_batch(
            dsn,
            user_agent=user_agent,
            cache_dir=cache_dir,
            limit=batch_size,
        )
        last_res = res
        inv = res["total_distinct_exceptions_investigated"]
        if inv == 0:
            break
        totals["batches_completed"] += 1
        totals["total_distinct_exceptions_investigated"] += inv
        totals["newly_verified_figures"] += res["newly_verified_figures"]
        totals["partial_findings"] += res["partial_findings"]
        totals["abstained_insufficient_evidence"] += res["unresolved_remaining_open"]
        totals["errors"] += res["errors"]
        totals["sec_network_requests"] += res["sec_stats"]["network_requests"]
        totals["sec_cache_hits"] += res["sec_stats"]["cache_hits"]
        if checkpoint_file:
            checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
            checkpoint_file.write_text(
                json.dumps(
                    {
                        "batch_num": batch_num,
                        "totals": totals,
                        "post_counts": res["post_counts"],
                        "elapsed_seconds": round(time.monotonic() - started, 2),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        print(
            f"[statement batch {batch_num}] investigated={inv} verified={res['newly_verified_figures']} "
            f"partial={res['partial_findings']} abstained={res['unresolved_remaining_open']} "
            f"open_left={res['post_counts']['open']} errors={res['errors']}",
            flush=True,
        )
        if res["post_counts"]["open"] == 0 or (inv == res["errors"]):
            break

    with psycopg.connect(dsn, sslmode="require") as conn:
        final_counts = _snapshot_exception_counts(conn)

    return {
        "mode": "statement_drain",
        "groq_calls": 0,
        "token_consumption": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        **totals,
        "initial_counts": initial_counts,
        "final_counts": final_counts,
        "processing_time_seconds": round(time.monotonic() - started, 2),
    }


def _fetch_prioritized_ai_candidates(conn: Any, *, limit: int) -> list[tuple[Any, ...]]:
    """Prioritize open exceptions by recency, materiality, sector, and metric."""
    return conn.execute(
        """
        SELECT e.id, e.cik, e.accession, e.fiscal_year, e.fiscal_quarter, e.period_end::text,
               e.metric, e.filing_version_id, e.source_run_id,
               COALESCE(r.sector_profile, 'non_sp500') AS sector_profile,
               COALESCE(ABS(q.cash_usd_m), 0) + COALESCE(ABS(q.ocf_ytd_usd_m), 0) AS materiality_m
          FROM public.exceptions e
          LEFT JOIN public.company_registry r ON r.cik = e.cik
          LEFT JOIN public.company_quarterly_facts q
            ON q.cik = e.cik AND q.fiscal_year = e.fiscal_year AND q.fiscal_quarter = e.fiscal_quarter
         WHERE e.investigation_status = 'open'
         ORDER BY
           COALESCE(e.fiscal_year, 0) DESC,
           COALESCE(e.fiscal_quarter, 0) DESC,
           CASE COALESCE(r.sector_profile, 'industrial')
             WHEN 'industrial' THEN 0
             WHEN 'utility' THEN 1
             WHEN 'reit' THEN 2
             ELSE 3
           END ASC,
           CASE e.metric WHEN 'capex_ytd_usd_m' THEN 0 ELSE 1 END ASC,
           materiality_m DESC,
           e.id ASC
         LIMIT %s
        """,
        (limit,),
    ).fetchall()


def run_prioritized_ai_batch(
    dsn: str,
    *,
    user_agent: str,
    cache_dir: Path = sec_client.DEFAULT_CACHE_DIR,
    max_ai_jobs: int = 10,
    token_budget: int = 40000,
) -> dict[str, Any]:
    """Run quota-aware, prioritized AI investigations on remaining open exceptions."""
    started = time.monotonic()
    with psycopg.connect(dsn, sslmode="require") as conn:
        pre_counts = _snapshot_exception_counts(conn)
        cooldown = iq.get_api_rate_limit_cooldown(conn, provider="groq")
        if cooldown:
            return {
                "mode": "ai",
                "deferred_for_cooldown": True,
                "cooldown": cooldown,
                "pre_counts": pre_counts,
                "post_counts": pre_counts,
                "processing_time_seconds": round(time.monotonic() - started, 2),
            }
        candidates = _fetch_prioritized_ai_candidates(conn, limit=max_ai_jobs)

    investigated = 0
    verified = 0
    confirmed = 0
    partial = 0
    insufficient = 0
    total_tokens = 0
    prompt_tokens = 0
    completion_tokens = 0
    deferred = False

    for exc_id, cik, accn, fy, fq, pend, metric, fv_id, run_id, sector, _ in candidates:
        if total_tokens >= token_budget:
            break
        try:
            payload = _load_companyfacts_cached(cik, user_agent=user_agent, cache_dir=cache_dir)
            record = _build_record_from_payload(payload, cik, accn, pend)
            toolbox = aip.SecFilingToolbox(record, source_ref="sec_edgar_live")
            ev_dict = _filter_relevant_evidence(
                {eid: ev.model_dump(mode="json") for eid, ev in toolbox.evidence.items()},
                tags_str="",
                metric=metric,
            )
            out = aip.investigate_with_tools(
                accession=accn,
                period_end=pend,
                metric=metric,
                toolbox=toolbox,
                quarter=int(fq or 4),
                max_tool_iters=0,
                api_max_retries=1,
                tool_token_budget=2000,
                prompt_token_budget=2800,
                pre_fetch=True,
            )
            if out.error:
                if out.retry_after is not None or "HTTP 429" in out.error:
                    with psycopg.connect(dsn, sslmode="require") as conn:
                        iq.record_api_rate_limit_cooldown(
                            conn,
                            provider="groq",
                            retry_after_seconds=out.retry_after if out.retry_after is not None else 60.0,
                            reason=out.error,
                        )
                    deferred = True
                    break
                continue
            if out.verification and out.verification.decision == "abstain" and out.proposal is not None:
                partial_res = aip.build_deterministic_partial_resolution(
                    record, metric, toolbox.evidence, toolbox.disclosure_facts
                )
                if partial_res is not None:
                    upd_prop = out.proposal.model_copy(update={
                        "status": "partial_resolution",
                        "proposed_value": None,
                        "partial_resolution": partial_res,
                        "evidence_ids": out.proposal.evidence_ids or [k for k in toolbox.evidence if toolbox.evidence[k].value is not None][:2],
                    })
                    out.proposal = upd_prop
                    out.verification = aip.verify_proposal(
                        upd_prop, toolbox.evidence, record, quarter=int(fq or 4), disclosure_facts=toolbox.disclosure_facts
                    )
            investigated += 1
            t_tok = int(getattr(out, "total_tokens", 0) or 0)
            total_tokens += t_tok

            ver = out.verification.model_dump(mode="json") if out.verification else {}
            decision = ver.get("decision", "abstain")
            if decision in ("accept_for_human_review", "accept_deterministic"):
                verified += 1
            elif decision == "confirm_existing":
                confirmed += 1
            elif decision == "partial_resolution":
                partial += 1
            else:
                insufficient += 1

            summary = {
                "accession": accn,
                "period_end": pend,
                "metric": metric,
                "resolution_path": "ai_prioritized",
                "ai_skipped": False,
                "final_decision": decision,
                "value_usd_m": ver.get("verified_value_usd_m"),
                "proposal": out.proposal.model_dump(mode="json") if out.proposal else None,
                "verification": ver,
                "tool_trace": out.tool_trace,
                "total_tokens": t_tok,
                "disclosure_facts": {fid: f.model_dump(mode="json") for fid, f in toolbox.disclosure_facts.items()},
            }
            with psycopg.connect(dsn, sslmode="require") as conn:
                ep.persist_investigation_outcome(
                    conn,
                    summary,
                    ev_dict,
                    cik=cik,
                    fiscal_year=int(fy) if fy else int(pend[:4]),
                    fiscal_quarter=int(fq) if fq else None,
                    filing_version_id=fv_id,
                    source_run_id=run_id,
                    actor="batch_ai_prioritized",
                    auto_publish=True,
                )
        except aip.GroqHttpError as gerr:
            if gerr.status_code == 429:
                with psycopg.connect(dsn, sslmode="require") as conn:
                    iq.record_api_rate_limit_cooldown(
                        conn,
                        provider="groq",
                        retry_after_seconds=gerr.retry_after or 60.0,
                        reason="Groq rate limit during prioritized AI batch",
                    )
                deferred = True
                break
            raise

    with psycopg.connect(dsn, sslmode="require") as conn:
        post_counts = _snapshot_exception_counts(conn)

    elapsed = round(time.monotonic() - started, 2)
    avg_sec = elapsed / max(1, investigated)
    est_hours = round((post_counts["open"] * avg_sec) / 3600.0, 2) if investigated else None
    return {
        "mode": "ai",
        "deferred_for_cooldown": deferred,
        "total_distinct_exceptions_investigated": investigated,
        "newly_verified_figures": verified,
        "existing_figures_confirmed": confirmed,
        "partial_findings": partial,
        "insufficient_evidence": insufficient,
        "pending_investigations": post_counts["open"],
        "token_consumption": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        },
        "pre_counts": pre_counts,
        "post_counts": post_counts,
        "processing_time_seconds": elapsed,
        "estimated_backlog_clearance_hours_at_current_rate": est_hours,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Scaled deterministic + prioritized AI investigation runner")
    parser.add_argument("--dsn", default=os.environ.get("INVESTIGATION_DB_URL") or os.environ.get("NEON_DATABASE_URL", ""))
    parser.add_argument("--user-agent", default=os.environ.get("SEC_USER_AGENT", "FilingSignal/2.1 contact@filingsignal.local"))
    parser.add_argument("--mode", choices=("deterministic", "statement", "ai"), default="deterministic")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--max-batches", type=int, default=None)
    parser.add_argument("--checkpoint-file", default=None)
    parser.add_argument("--max-ai-jobs", type=int, default=10)
    parser.add_argument("--token-budget", type=int, default=40000)
    args = parser.parse_args()
    if not args.dsn:
        raise SystemExit("Provide --dsn or INVESTIGATION_DB_URL / NEON_DATABASE_URL")

    if args.mode == "deterministic":
        pub_pre = auto_publish_verified_awaiting_resolutions(args.dsn)
        res = run_deterministic_batch(args.dsn, user_agent=args.user_agent, limit=args.limit)
        pub_post = auto_publish_verified_awaiting_resolutions(args.dsn)
        with psycopg.connect(args.dsn, sslmode="require") as conn:
            res["post_counts"] = _snapshot_exception_counts(conn)
        res["awaiting_approval_reconciliation"] = {"pre": pub_pre, "post": pub_post}
    elif args.mode == "statement":
        if args.limit is not None:
            res = run_statement_aware_batch(args.dsn, user_agent=args.user_agent, limit=args.limit)
        else:
            cp = Path(args.checkpoint_file) if args.checkpoint_file else (sec_client.DEFAULT_CACHE_DIR.parent / "statement_backlog_checkpoint.json")
            res = run_statement_drain(
                args.dsn,
                user_agent=args.user_agent,
                batch_size=args.batch_size,
                max_batches=args.max_batches,
                checkpoint_file=cp,
            )
    else:
        res = run_prioritized_ai_batch(
            args.dsn,
            user_agent=args.user_agent,
            max_ai_jobs=args.max_ai_jobs,
            token_budget=args.token_budget,
        )
    print(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
