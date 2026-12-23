"""PostgreSQL persistence layer for FilingSignal exception workflow (resolution overlay architecture)."""

import hashlib
import json
from pathlib import Path
from typing import Any

MIGRATIONS_PATH = Path(__file__).resolve().parents[1] / "sql" / "exception_workflow_migrations.sql"


def apply_migrations(conn: Any, sql_path: Path = MIGRATIONS_PATH) -> None:
    """Apply additive exception-workflow migrations idempotently."""
    sql = sql_path.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(sql)
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise


def _idempotency_key(exception_id: int, summary: dict[str, Any]) -> str:
    payload = {
        "exception_id": exception_id,
        "resolution_path": summary.get("resolution_path", ""),
        "proposal_status": (summary.get("proposal") or {}).get("status", summary.get("final_decision", "")),
        "value_usd_m": summary.get("value_usd_m"),
        "cited": sorted((summary.get("proposal") or {}).get("evidence_ids", [])),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def persist_investigation_outcome(
    conn: Any,
    summary: dict[str, Any],
    evidence_items: dict[str, dict[str, Any]] | None = None,
    *,
    disclosure_facts: dict[str, dict[str, Any]] | None = None,
    cik: str,
    fiscal_year: int | None = None,
    fiscal_quarter: int | None = None,
    filing_version_id: int | None = None,
    source_run_id: int | None = None,
    source_mode: str = "sector_fsds",
    actor: str = "dagster_investigation",
    in_transaction: bool = False,
    auto_publish: bool = False,
) -> dict[str, Any]:
    """Persist exception, evidence, pending-approval resolution, and immutable audit events transactionally."""
    accession = summary["accession"]
    period_end = summary["period_end"]
    metric = summary["metric"]
    scope = (summary.get("proposal") or {}).get("scope", "consolidated")
    decision = summary["final_decision"]

    if decision in ("accept_for_human_review", "accept_deterministic"):
        inv_status = "awaiting_approval"
        approval_status = "pending_human_approval"
        event_type = "proposal_verified_awaiting_approval"
    elif decision == "partial_resolution":
        inv_status = "partial_resolution"
        approval_status = "partial_unverified"
        event_type = "partial_resolution_recorded"
    elif decision == "abstain":
        inv_status = "abstained"
        approval_status = "abstained"
        event_type = "investigation_abstained"
    else:
        inv_status = "open"
        approval_status = "rejected"
        event_type = "proposal_rejected"

    proposal = summary.get("proposal") or {}
    ver = summary.get("verification") or {}
    prop_status = proposal.get("status", "deterministic_resolved" if summary.get("ai_skipped") else decision)
    proposed_val = proposal.get("proposed_value")
    verified_val = None if decision == "partial_resolution" else summary.get("value_usd_m")
    basis = summary.get("basis") or ver.get("reconciliation_basis", "")
    explanation = proposal.get("explanation") or ver.get("reason", "")
    cited_ids = proposal.get("evidence_ids", [])
    rule_id = ver.get("rule_id") or proposal.get("rule_id") or ""
    rule_version = ver.get("rule_version") or proposal.get("rule_version") or ""
    calc_trace = ver.get("calculation_trace") or {}
    partial_res = proposal.get("partial_resolution")

    with conn.cursor() as cur:
        if not in_transaction:
            cur.execute("BEGIN")
        try:
            cur.execute(
                """
                INSERT INTO public.exceptions (
                  cik, accession, fiscal_year, fiscal_quarter, period_end, metric, scope,
                  filing_version_id, source_run_id, source_mode, investigation_status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (cik, accession, period_end, metric, scope) DO UPDATE
                  SET filing_version_id = COALESCE(EXCLUDED.filing_version_id, public.exceptions.filing_version_id),
                      source_run_id = COALESCE(EXCLUDED.source_run_id, public.exceptions.source_run_id),
                      investigation_status = CASE
                        WHEN public.exceptions.investigation_status = 'approved' THEN 'approved'
                        ELSE EXCLUDED.investigation_status
                      END,
                      updated_at = now()
                RETURNING id
                """,
                (cik.zfill(10), accession, fiscal_year, fiscal_quarter, period_end, metric, scope,
                 filing_version_id, source_run_id, source_mode, inv_status),
            )
            exception_id = cur.fetchone()[0]

            if evidence_items:
                for eid, item in evidence_items.items():
                    cur.execute(
                        """
                        INSERT INTO public.evidence (
                          exception_id, evidence_id, cik, accession, period_end, concept,
                          taxonomy_version, dimensions, quarters, value, conflict, candidate_values,
                          unit, scale, statement_label, source_ref
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                        ON CONFLICT (exception_id, evidence_id) DO NOTHING
                        """,
                        (
                            exception_id, eid, item["cik"], item["accession"], item["period_end"],
                            item["concept"], item.get("version", ""), item.get("dimensions", ""),
                            item.get("quarters", 0), item.get("value"), bool(item.get("conflict", False)),
                            json.dumps([str(v) for v in item.get("candidate_values", [])]),
                            item.get("unit", "USD"), item.get("scale", 1),
                            item.get("statement_label", ""), item.get("source_ref", ""),
                        ),
                    )

            if disclosure_facts:
                for fid, df in disclosure_facts.items():
                    cur.execute(
                        """
                        INSERT INTO public.evidence (
                          exception_id, evidence_id, cik, accession, period_end, concept,
                          taxonomy_version, dimensions, quarters, value, conflict, candidate_values,
                          unit, scale, statement_label, source_ref
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                        ON CONFLICT (exception_id, evidence_id) DO NOTHING
                        """,
                        (
                            exception_id,
                            fid,
                            df.get("cik", cik.zfill(10)),
                            df.get("accession", accession),
                            period_end,
                            df.get("concept") or df.get("row_label") or fid,
                            df.get("version", ""),
                            df.get("dimensions", ""),
                            df.get("quarters", 0),
                            df.get("value"),
                            bool(df.get("conflict", False)),
                            json.dumps([str(v) for v in df.get("candidate_values", [])]),
                            df.get("unit", "USD"),
                            df.get("scale", 1),
                            df.get("row_label", ""),
                            df.get("source_ref", ""),
                        ),
                    )
                    cur.execute(
                        "SELECT id FROM public.evidence WHERE exception_id = %s AND evidence_id = %s",
                        (exception_id, fid),
                    )
                    ev_pk_id = cur.fetchone()[0]
                    cur.execute(
                        """
                        INSERT INTO public.disclosure_facts (
                          evidence_id, extraction_method, table_headers, row_label, period_label,
                          measurement_basis, is_explicit_zero, is_missing, ambiguous_header, conflict_sources
                        )
                        VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (evidence_id) DO NOTHING
                        """,
                        (
                            ev_pk_id,
                            df["extraction_method"],
                            json.dumps(df.get("table_headers", [])),
                            df.get("row_label", ""),
                            df.get("period", ""),
                            df.get("measurement_basis", ""),
                            bool(df.get("is_explicit_zero", False)),
                            bool(df.get("is_missing", False)),
                            bool(df.get("ambiguous_header", False)),
                            json.dumps(df.get("conflict_sources", [])),
                        ),
                    )

            idem_key = _idempotency_key(exception_id, summary)
            cur.execute(
                """
                INSERT INTO public.resolutions (
                  exception_id, idempotency_key, resolution_path, proposal_status,
                  proposed_value_usd_m, verified_value_usd_m, verification_decision,
                  reconciliation_basis, explanation, cited_evidence_ids,
                  rule_id, rule_version, calculation_trace, partial_resolution, approval_status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING id
                """,
                (
                    exception_id, idem_key, summary.get("resolution_path", ""), prop_status,
                    proposed_val, verified_val, decision, basis, explanation,
                    json.dumps(cited_ids), rule_id, rule_version,
                    json.dumps(calc_trace, default=str),
                    json.dumps(partial_res, default=str) if partial_res is not None else None,
                    approval_status,
                ),
            )
            row = cur.fetchone()
            if row is not None:
                resolution_id = row[0]
            else:
                cur.execute("SELECT id FROM public.resolutions WHERE idempotency_key = %s", (idem_key,))
                resolution_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (
                    exception_id,
                    resolution_id,
                    event_type,
                    actor,
                    json.dumps({"decision": decision, "approval_status": approval_status, "value_usd_m": verified_val}),
                ),
            )
            audit_id = cur.fetchone()[0]

            # Automatically publish verified & fresh corrections; suspend invalidated overlays on reject/abstain/partial
            if auto_publish and decision in ("accept_for_human_review", "accept_deterministic") and approval_status == "pending_human_approval":
                cur.execute(
                    """
                    SELECT approval_status, published, audit_id
                      FROM public.auto_publish_verified_resolution(%s, %s, %s, %s)
                    """,
                    (exception_id, resolution_id, f"auto:{actor}", basis or "verified_and_fresh"),
                )
                pub_row = cur.fetchone()
                if pub_row and pub_row[1]:
                    approval_status = pub_row[0]
                    inv_status = "approved"
                    if pub_row[2] is not None:
                        audit_id = pub_row[2]
            elif decision == "reject":
                cur.execute(
                    "SELECT * FROM public.suspend_exception_overlay(%s, %s, %s)",
                    (exception_id, actor, ver.get("reason") or "invalidated by independent verification"),
                )

            if not in_transaction:
                cur.execute("COMMIT")
        except Exception:
            if not in_transaction:
                cur.execute("ROLLBACK")
            raise
    return {
        "exception_id": exception_id,
        "resolution_id": resolution_id,
        "audit_id": audit_id,
        "investigation_status": inv_status,
        "approval_status": approval_status,
    }


def record_human_decision(
    conn: Any,
    *,
    exception_id: int,
    resolution_id: int,
    approved: bool,
    reviewer: str,
    note: str = "",
) -> dict[str, Any]:
    """Transactionally approve/reject via shared PostgreSQL function public.approve_exception_resolution."""
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                SELECT exception_id, resolution_id, approval_status, audit_id
                  FROM public.approve_exception_resolution(%s, %s, %s, %s, %s)
                """,
                (exception_id, resolution_id, approved, reviewer, note),
            )
            exc_id, res_id, approval_status, audit_id = cur.fetchone()
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {
        "exception_id": exc_id,
        "resolution_id": res_id,
        "approval_status": approval_status,
        "audit_id": audit_id,
    }


def suspend_resolution_overlay(
    conn: Any,
    *,
    exception_id: int,
    actor: str,
    reason: str,
) -> dict[str, Any] | None:
    """Suspend an active approved overlay if independent verification invalidates it."""
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                "SELECT exception_id, resolution_id, approval_status, audit_id FROM public.suspend_exception_overlay(%s, %s, %s)",
                (exception_id, actor, reason),
            )
            row = cur.fetchone()
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    if row is None:
        return None
    return {"exception_id": row[0], "resolution_id": row[1], "approval_status": row[2], "audit_id": row[3]}


def submit_dispute(
    conn: Any,
    *,
    exception_id: int,
    author_email: str,
    reason: str,
    supporting_evidence_refs: list[str] | None = None,
    resolution_id: int | None = None,
    parent_id: int | None = None,
) -> dict[str, Any]:
    """Record a user dispute/comment (never mutates financial data) and enqueue reinvestigation if top-level dispute."""
    from investigation_queue import enqueue_investigation_job

    refs = supporting_evidence_refs or []
    status = "comment" if parent_id is not None else "open"
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                "SELECT cik, accession, period_end::text, fiscal_year, fiscal_quarter, metric, scope FROM public.exceptions WHERE id = %s",
                (exception_id,),
            )
            exc = cur.fetchone()
            if exc is None:
                raise RuntimeError(f"Exception {exception_id} not found")
            cik, accession, period_end, fy, fq, metric, scope = exc

            cur.execute(
                """
                INSERT INTO public.exception_disputes (
                  exception_id, resolution_id, parent_id, author_email, reason, supporting_evidence_refs, status
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
                RETURNING id, status
                """,
                (exception_id, resolution_id, parent_id, author_email, reason, json.dumps(refs), status),
            )
            dispute_id, dispute_status = cur.fetchone()
            cur.execute(
                """
                INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (
                    exception_id,
                    resolution_id,
                    "dispute_comment_added" if parent_id is not None else "dispute_submitted",
                    author_email,
                    json.dumps({"dispute_id": dispute_id, "reason": reason, "supporting_evidence_refs": refs}),
                ),
            )
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise

    reinvestigation_job = None
    if parent_id is None:
        reinvestigation_job = enqueue_investigation_job(
            conn,
            cik=cik,
            accession=accession,
            period_end=period_end,
            metric=metric,
            fiscal_year=fy,
            fiscal_quarter=fq,
            scope=scope,
            requested_by=f"dispute:{author_email}",
        )
    return {"dispute_id": dispute_id, "status": dispute_status, "reinvestigation_job": reinvestigation_job}


def supersede_approved_resolutions(
    conn: Any,
    *,
    cik: str,
    period_end: str,
    new_accession: str,
    new_source_run_id: int,
    actor: str = "system",
) -> list[dict[str, Any]]:
    """Mark approved resolutions superseded when a newer filing/revision arrives, preserving audit history."""
    norm_cik = cik.zfill(10)
    superseded: list[dict[str, Any]] = []
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                SELECT e.id, e.accession, e.source_run_id, r.id
                  FROM public.exceptions e
                  JOIN public.resolutions r ON r.exception_id = e.id
                 WHERE e.cik = %s
                   AND e.period_end = %s
                   AND r.approval_status = 'approved'
                   AND (e.accession <> %s OR e.source_run_id IS DISTINCT FROM %s)
                   FOR UPDATE
                """,
                (norm_cik, period_end, new_accession, new_source_run_id),
            )
            rows = cur.fetchall()
            for exc_id, old_acc, old_run_id, res_id in rows:
                cur.execute(
                    "UPDATE public.resolutions SET approval_status = 'superseded' WHERE id = %s",
                    (res_id,),
                )
                cur.execute(
                    "UPDATE public.exceptions SET investigation_status = 'superseded', updated_at = now() WHERE id = %s",
                    (exc_id,),
                )
                cur.execute(
                    """
                    INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
                    VALUES (%s, %s, 'resolution_superseded', %s, %s::jsonb)
                    RETURNING id
                    """,
                    (
                        exc_id,
                        res_id,
                        actor,
                        json.dumps({
                            "previous_accession": old_acc,
                            "previous_source_run_id": old_run_id,
                            "new_accession": new_accession,
                            "new_source_run_id": new_source_run_id,
                        }),
                    ),
                )
                audit_id = cur.fetchone()[0]
                superseded.append({"exception_id": exc_id, "resolution_id": res_id, "audit_id": audit_id})
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return superseded
