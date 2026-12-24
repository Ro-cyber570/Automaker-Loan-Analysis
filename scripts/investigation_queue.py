"""Persistent PostgreSQL investigation job queue integrated with exceptions & Dagster."""

import json
import re
import secrets
from typing import Any

from exception_persistence import persist_investigation_outcome


def enqueue_investigation_job(
    conn: Any,
    *,
    cik: str,
    accession: str,
    period_end: str,
    metric: str,
    fiscal_year: int | None = None,
    fiscal_quarter: int | None = None,
    scope: str = "consolidated",
    requested_by: str = "admin",
    max_attempts: int = 3,
) -> dict[str, Any]:
    """Enqueue an investigation job, preventing duplicate active jobs for the same exception."""
    if not 1 <= max_attempts <= 3:
        raise ValueError("max_attempts must be between 1 and 3")
    norm_cik = cik.zfill(10)
    fy = fiscal_year if fiscal_year is not None else int(period_end[:4])

    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                SELECT fiscal_year, fiscal_quarter, source_run_id
                  FROM public.company_quarterly_facts
                 WHERE cik = %s AND accession = %s AND period_end = %s
                 ORDER BY fiscal_year DESC, fiscal_quarter DESC
                 LIMIT 1
                """,
                (norm_cik, accession, period_end),
            )
            cqf_row = cur.fetchone()
            resolved_fy = cqf_row[0] if cqf_row and cqf_row[0] is not None else fy
            resolved_fq = cqf_row[1] if cqf_row and cqf_row[1] is not None else fiscal_quarter
            resolved_run_id = cqf_row[2] if cqf_row else None

            cur.execute(
                """
                INSERT INTO public.exceptions (
                  cik, accession, fiscal_year, fiscal_quarter, period_end, metric, scope, source_run_id, investigation_status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open')
                ON CONFLICT (cik, accession, period_end, metric, scope) DO UPDATE
                  SET source_run_id = COALESCE(EXCLUDED.source_run_id, public.exceptions.source_run_id),
                      fiscal_year = COALESCE(EXCLUDED.fiscal_year, public.exceptions.fiscal_year),
                      fiscal_quarter = COALESCE(EXCLUDED.fiscal_quarter, public.exceptions.fiscal_quarter),
                      updated_at = now()
                RETURNING id
                """,
                (norm_cik, accession, resolved_fy, resolved_fq, period_end, metric, scope, resolved_run_id),
            )
            exception_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO public.investigation_jobs (exception_id, status, max_attempts, requested_by)
                VALUES (%s, 'queued', %s, %s)
                ON CONFLICT (exception_id) WHERE status IN ('queued', 'claimed') DO NOTHING
                RETURNING id, status, attempt_count
                """,
                (exception_id, max_attempts, requested_by),
            )
            row = cur.fetchone()
            if row is not None:
                job_id, status, attempt_count = row
                deduplicated = False
                cur.execute(
                    """
                    INSERT INTO public.audit_history (exception_id, event_type, actor, payload)
                    VALUES (%s, 'investigation_job_enqueued', %s, %s::jsonb)
                    """,
                    (exception_id, requested_by, json.dumps({"job_id": job_id, "max_attempts": max_attempts})),
                )
            else:
                cur.execute(
                    """
                    SELECT id, status, attempt_count
                      FROM public.investigation_jobs
                     WHERE exception_id = %s AND status IN ('queued', 'claimed')
                     LIMIT 1
                    """,
                    (exception_id,),
                )
                job_id, status, attempt_count = cur.fetchone()
                deduplicated = True
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {
        "job_id": job_id,
        "exception_id": exception_id,
        "status": status,
        "attempt_count": attempt_count,
        "deduplicated": deduplicated,
    }


def enqueue_recovery_queue_exceptions(
    conn: Any,
    *,
    fields: tuple[str, ...] = ("current_debt_usd_m", "capex_ytd_usd_m"),
    limit: int = 20,
    requested_by: str = "recovery_queue",
) -> list[dict[str, Any]]:
    """Create exceptions and queued investigation jobs from active sector_audit_queue rows."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT ON (q.cik, q.accession, q.period_end, q.field)
                   q.cik, q.accession, q.period_end::text, q.field, c.fiscal_year, c.fiscal_quarter
              FROM public.sector_audit_queue q
              JOIN public.company_quarterly_facts c
                ON c.cik = q.cik AND c.accession = q.accession AND c.period_end = q.period_end
             WHERE q.field = ANY(%s)
             ORDER BY q.cik, q.accession, q.period_end DESC, q.field, q.loaded_at DESC
             LIMIT %s
            """,
            (list(fields), limit),
        )
        candidates = cur.fetchall()

    results = []
    for cik, accession, period_end, metric, fy, fq in candidates:
        results.append(
            enqueue_investigation_job(
                conn,
                cik=cik,
                accession=accession,
                period_end=period_end,
                metric=metric,
                fiscal_year=fy,
                fiscal_quarter=fq,
                requested_by=requested_by,
            )
        )
    return results


def import_recovery_queue_tickets(
    conn: Any,
    *,
    cik: str | None = None,
    fields: tuple[str, ...] = ("current_debt_usd_m", "capex_ytd_usd_m"),
    limit: int = 200,
    actor: str = "recovery_queue_sync",
) -> dict[str, Any]:
    """Import genuine unresolved recovery-queue entries as open exception tickets without creating jobs."""
    norm_cik = cik.zfill(10) if cik else None
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cik_filter = "AND q.cik = %s" if norm_cik else ""
            params: list[Any] = [list(fields)]
            if norm_cik:
                params.append(norm_cik)
            params.append(max(1, min(500, int(limit))))
            cur.execute(
                f"""
                WITH candidates AS (
                  SELECT DISTINCT ON (q.cik, q.accession, q.period_end, q.field)
                         q.cik, q.accession, c.fiscal_year, c.fiscal_quarter,
                         q.period_end, q.field AS metric, c.source_run_id
                    FROM public.sector_audit_queue q
                    JOIN public.company_quarterly_facts c
                      ON c.cik = q.cik AND c.accession = q.accession AND c.period_end = q.period_end
                   WHERE q.field = ANY(%s)
                     AND c.source_run_id IS NOT NULL
                     AND (
                       (q.field = 'current_debt_usd_m' AND c.current_debt_usd_m IS NULL)
                       OR (q.field = 'capex_ytd_usd_m' AND c.capex_ytd_usd_m IS NULL)
                       OR c.data_status = 'review'
                     )
                     {cik_filter}
                   ORDER BY q.cik, q.accession, q.period_end DESC, q.field, q.loaded_at DESC
                   LIMIT %s
                )
                INSERT INTO public.exceptions (
                  cik, accession, fiscal_year, fiscal_quarter, period_end, metric, scope, source_run_id, investigation_status
                )
                SELECT cik, accession, fiscal_year, fiscal_quarter, period_end, metric, 'consolidated', source_run_id, 'open'
                  FROM candidates
                ON CONFLICT (cik, accession, period_end, metric, scope) DO NOTHING
                RETURNING id
                """,
                params,
            )
            ids = [r[0] for r in cur.fetchall()]
            for exc_id in ids:
                cur.execute(
                    """
                    INSERT INTO public.audit_history (exception_id, event_type, actor, payload)
                    VALUES (%s, 'recovery_ticket_imported', %s, '{}'::jsonb)
                    """,
                    (exc_id, actor),
                )
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {"imported": len(ids), "exception_ids": ids}


def group_company_exceptions(items: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Group a company's exceptions by (metric, underlying_cause)."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        metric = item["metric"]
        review = (item.get("review") or "").lower()
        if "presentation linkbase" in review or "companyfacts" in review:
            cause = "missing_presentation_context"
        elif "no verified consolidated total" in review:
            cause = "unmapped_or_segmented_debt"
        elif "capital spending" in review or metric == "capex_ytd_usd_m":
            cause = "missing_or_unmapped_capex"
        else:
            cause = "general_review"
        groups.setdefault((metric, cause), []).append(item)
    return groups


def run_company_grouped_investigations(
    conn: Any,
    *,
    cik: str,
    fsds_dir: str = "",
    record_json_by_accession: dict[str, str] | None = None,
    mock_ai_response_json: str = "",
    max_jobs: int = 10,
    max_ai_calls: int = 2,
) -> dict[str, Any]:
    """Investigate a company's exceptions in metric/cause groups, avoiding redundant AI calls."""
    from dagster_investigation import investigate_queued_job

    norm_cik = cik.zfill(10)
    import_recovery_queue_tickets(conn, cik=norm_cik, limit=max_jobs)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT e.id, e.cik, e.accession, e.fiscal_year, e.fiscal_quarter, e.period_end::text,
                   e.metric, e.source_run_id,
                   COALESCE((SELECT q.review FROM public.sector_audit_queue q
                              WHERE q.cik = e.cik AND q.accession = e.accession AND q.field = e.metric
                              LIMIT 1), '') AS review
              FROM public.exceptions e
             WHERE e.cik = %s
               AND e.investigation_status IN ('open', 'waiting_for_ai_capacity', 'abstained')
             ORDER BY e.metric ASC, e.period_end DESC
             LIMIT %s
            """,
            (norm_cik, max(1, min(25, int(max_jobs)))),
        )
        rows = [
            {
                "exception_id": r[0],
                "cik": r[1],
                "accession": r[2],
                "fiscal_year": r[3],
                "fiscal_quarter": r[4],
                "period_end": r[5],
                "metric": r[6],
                "source_run_id": r[7],
                "review": r[8],
            }
            for r in cur.fetchall()
        ]

    groups = group_company_exceptions(rows)
    ai_calls_used = 0
    outcomes: list[dict[str, Any]] = []
    for (metric, cause), members in groups.items():
        group_needs_ai = False
        for idx, m in enumerate(members):
            if group_needs_ai and ai_calls_used >= max_ai_calls:
                outcomes.append({
                    "exception_id": m["exception_id"],
                    "accession": m["accession"],
                    "group": f"{metric}:{cause}",
                    "status": "skipped_redundant_ai_budget",
                })
                continue

            rec_json = (record_json_by_accession or {}).get(m["accession"], "")
            cooldown = get_api_rate_limit_cooldown(conn, provider="groq")
            cfg = {
                "ops": {
                    "load_exception_target": {
                        "config": {
                            "cik": m["cik"],
                            "accession": m["accession"],
                            "period_end": m["period_end"],
                            "metric": m["metric"],
                            "quarter": m["fiscal_quarter"] or 4,
                            "fsds_dir": fsds_dir,
                            "record_json": rec_json,
                            "mock_ai_response_json": mock_ai_response_json,
                            "ai_cooldown_seconds": cooldown["remaining_seconds"] if cooldown else 0.0,
                        }
                    }
                }
            }
            res = investigate_queued_job.execute_in_process(run_config=cfg)
            summary = res.output_for_node("verify_and_record_outcome")
            bundle = res.output_for_node("retrieve_trusted_evidence_no_retry")
            if not summary.get("ai_skipped"):
                ai_calls_used += 1
                if summary.get("final_decision") in ("abstain", "partial_resolution"):
                    group_needs_ai = True
            persisted = persist_investigation_outcome(
                conn,
                summary,
                evidence_items=bundle["evidence"],
                disclosure_facts=summary.get("disclosure_facts"),
                cik=m["cik"],
                fiscal_year=m["fiscal_year"],
                fiscal_quarter=m["fiscal_quarter"],
                source_run_id=m["source_run_id"],
                actor="company_grouped_worker",
                auto_publish=True,
            )
            outcomes.append({
                "exception_id": m["exception_id"],
                "accession": m["accession"],
                "group": f"{metric}:{cause}",
                "ai_skipped": bool(summary.get("ai_skipped")),
                "approval_status": persisted["approval_status"],
                "value_usd_m": summary.get("value_usd_m"),
            })
    return {
        "cik": norm_cik,
        "groups": len(groups),
        "ai_calls_used": ai_calls_used,
        "outcomes": outcomes,
    }


def claim_next_investigation_job(
    conn: Any,
    *,
    worker_id: str,
    lease_seconds: int = 300,
) -> dict[str, Any] | None:
    """Atomically claim next queued or lease-expired job using FOR UPDATE SKIP LOCKED."""
    token = secrets.token_hex(16)
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            # Transition expired final-attempt jobs to dead_letter so they never remain stuck.
            cur.execute(
                """
                UPDATE public.investigation_jobs
                   SET status = 'dead_letter',
                       failure_reason = CASE
                         WHEN failure_reason = '' THEN 'lease expired on final attempt'
                         ELSE failure_reason || '; lease expired on final attempt'
                       END,
                       updated_at = now()
                 WHERE status = 'claimed'
                   AND lease_expires_at < now()
                   AND attempt_count >= max_attempts
                RETURNING id, exception_id, attempt_count, max_attempts
                """
            )
            for dl_id, dl_exc_id, dl_att, dl_max in cur.fetchall():
                cur.execute(
                    """
                    INSERT INTO public.audit_history (exception_id, event_type, actor, payload)
                    VALUES (%s, 'investigation_job_dead_letter', %s, %s::jsonb)
                    """,
                    (dl_exc_id, f"worker:{worker_id}", json.dumps({
                        "job_id": dl_id, "attempt": dl_att, "max_attempts": dl_max,
                        "reason": "lease expired on final attempt",
                    })),
                )

            cur.execute(
                """
                SELECT j.id, j.exception_id, j.attempt_count, j.max_attempts
                  FROM public.investigation_jobs j
                 WHERE j.attempt_count < j.max_attempts
                   AND (j.next_attempt_at IS NULL OR j.next_attempt_at <= now())
                   AND (
                     j.status = 'queued'
                     OR (j.status = 'claimed' AND j.lease_expires_at < now())
                   )
                 ORDER BY j.created_at ASC, j.id ASC
                 LIMIT 1
                   FOR UPDATE SKIP LOCKED
                """
            )
            picked = cur.fetchone()
            if picked is None:
                cur.execute("COMMIT")
                return None
            job_id, exception_id, _, _ = picked

            cur.execute(
                """
                UPDATE public.investigation_jobs
                   SET status = 'claimed',
                       worker_id = %s,
                       claim_token = %s,
                       heartbeat_at = now(),
                       lease_expires_at = now() + make_interval(secs => %s),
                       attempt_count = attempt_count + 1,
                       updated_at = now()
                 WHERE id = %s
                RETURNING attempt_count, max_attempts
                """,
                (worker_id, token, lease_seconds, job_id),
            )
            attempt_count, max_attempts = cur.fetchone()

            cur.execute(
                """
                SELECT cik, accession, period_end::text, fiscal_year, fiscal_quarter, metric, scope,
                       filing_version_id, source_run_id
                  FROM public.exceptions
                 WHERE id = %s
                """,
                (exception_id,),
            )
            cik, accession, period_end, fy, fq, metric, scope, fv_id, run_id = cur.fetchone()
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {
        "job_id": job_id,
        "exception_id": exception_id,
        "worker_id": worker_id,
        "claim_token": token,
        "attempt_count": attempt_count,
        "max_attempts": max_attempts,
        "cik": cik,
        "accession": accession,
        "period_end": period_end,
        "fiscal_year": fy,
        "fiscal_quarter": fq,
        "metric": metric,
        "scope": scope,
        "filing_version_id": fv_id,
        "source_run_id": run_id,
    }


def heartbeat_investigation_job(
    conn: Any,
    *,
    job_id: int,
    worker_id: str,
    claim_token: str,
    lease_seconds: int = 300,
) -> bool:
    """Extend lease only if worker_id and claim_token still own the active claim."""
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                UPDATE public.investigation_jobs
                   SET heartbeat_at = now(),
                       lease_expires_at = now() + make_interval(secs => %s),
                       updated_at = now()
                 WHERE id = %s
                   AND status = 'claimed'
                   AND worker_id = %s
                   AND claim_token = %s
                RETURNING id
                """,
                (lease_seconds, job_id, worker_id, claim_token),
            )
            ok = cur.fetchone() is not None
            cur.execute("COMMIT")
            return ok
        except Exception:
            cur.execute("ROLLBACK")
            raise


def complete_investigation_job(
    conn: Any,
    *,
    job_id: int,
    worker_id: str,
    claim_token: str,
    dagster_run_id: str,
    summary: dict[str, Any],
    evidence_items: dict[str, dict[str, Any]] | None = None,
    disclosure_facts: dict[str, dict[str, Any]] | None = None,
    cik: str,
    fiscal_year: int | None = None,
    fiscal_quarter: int | None = None,
    filing_version_id: int | None = None,
    source_run_id: int | None = None,
) -> dict[str, Any]:
    """Atomically validate claim_token and persist outcome + job completion in one transaction."""
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                SELECT status, worker_id, claim_token
                  FROM public.investigation_jobs
                 WHERE id = %s
                   FOR UPDATE
                """,
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError(f"Job {job_id} not found")
            status, db_worker, db_token = row
            if status != "claimed" or db_worker != worker_id or db_token != claim_token:
                raise RuntimeError(f"Stale worker write rejected for job {job_id}")

            persisted = persist_investigation_outcome(
                conn,
                summary,
                evidence_items,
                disclosure_facts=disclosure_facts,
                cik=cik,
                fiscal_year=fiscal_year,
                fiscal_quarter=fiscal_quarter,
                filing_version_id=filing_version_id,
                source_run_id=source_run_id,
                actor=f"worker:{worker_id}",
                in_transaction=True,
                auto_publish=True,
            )

            cur.execute(
                """
                UPDATE public.investigation_jobs
                   SET status = 'succeeded',
                       next_attempt_at = NULL,
                       dagster_run_id = %s,
                       failure_reason = '',
                       updated_at = now()
                 WHERE id = %s AND status = 'claimed' AND worker_id = %s AND claim_token = %s
                RETURNING id
                """,
                (dagster_run_id, job_id, worker_id, claim_token),
            )
            if cur.fetchone() is None:
                raise RuntimeError(f"Stale worker write rejected on completion for job {job_id}")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise

    return {"job_id": job_id, "job_status": "succeeded", "dagster_run_id": dagster_run_id, **persisted}


def fail_investigation_job(
    conn: Any,
    *,
    job_id: int,
    worker_id: str,
    claim_token: str,
    reason: str,
    dagster_run_id: str | None = None,
) -> dict[str, Any]:
    """Record transient failure: requeue if attempt_count < max_attempts (<=3), else dead_letter."""
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                SELECT status, worker_id, claim_token, attempt_count, max_attempts, exception_id
                  FROM public.investigation_jobs
                 WHERE id = %s
                   FOR UPDATE
                """,
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError(f"Job {job_id} not found")
            status, db_worker, db_token, attempts, max_attempts, exc_id = row
            if status != "claimed" or db_worker != worker_id or db_token != claim_token:
                raise RuntimeError(f"Stale worker failure update rejected for job {job_id}")

            next_status = "queued" if attempts < max_attempts else "dead_letter"
            cur.execute(
                """
                UPDATE public.investigation_jobs
                   SET status = %s,
                       worker_id = CASE WHEN %s = 'queued' THEN NULL ELSE worker_id END,
                       claim_token = CASE WHEN %s = 'queued' THEN NULL ELSE claim_token END,
                       lease_expires_at = CASE WHEN %s = 'queued' THEN NULL ELSE lease_expires_at END,
                       dagster_run_id = COALESCE(%s, dagster_run_id),
                       failure_reason = %s,
                       updated_at = now()
                 WHERE id = %s
                """,
                (next_status, next_status, next_status, next_status, dagster_run_id, reason, job_id),
            )
            cur.execute(
                """
                INSERT INTO public.audit_history (exception_id, event_type, actor, payload)
                VALUES (%s, %s, %s, %s::jsonb)
                """,
                (
                    exc_id,
                    "investigation_job_requeued" if next_status == "queued" else "investigation_job_dead_letter",
                    f"worker:{worker_id}",
                    json.dumps({"job_id": job_id, "attempt": attempts, "max_attempts": max_attempts, "reason": reason}),
                ),
            )
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {"job_id": job_id, "job_status": next_status, "attempt_count": attempts, "max_attempts": max_attempts}


def get_api_rate_limit_cooldown(conn: Any, *, provider: str = "groq") -> dict[str, Any] | None:
    """Return active provider rate-limit cooldown if cooldown_until > now(), else None."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT provider,
                   cooldown_until::text,
                   reason,
                   GREATEST(0, EXTRACT(EPOCH FROM (cooldown_until - now())))::float AS remaining_seconds
              FROM public.api_rate_limits
             WHERE provider = %s
               AND cooldown_until > now()
            """,
            (provider,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {
        "provider": row[0],
        "cooldown_until": row[1],
        "reason": row[2],
        "remaining_seconds": float(row[3]),
    }


def record_api_rate_limit_cooldown(
    conn: Any,
    *,
    provider: str = "groq",
    retry_after_seconds: float,
    reason: str = "",
) -> dict[str, Any]:
    """Atomically extend shared provider cooldown_until across workers using GREATEST."""
    secs = max(1.0, float(retry_after_seconds))
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                INSERT INTO public.api_rate_limits (provider, cooldown_until, reason, updated_at)
                VALUES (%s, now() + make_interval(secs => %s), %s, now())
                ON CONFLICT (provider) DO UPDATE
                  SET cooldown_until = GREATEST(public.api_rate_limits.cooldown_until, EXCLUDED.cooldown_until),
                      reason = CASE
                        WHEN EXCLUDED.cooldown_until >= public.api_rate_limits.cooldown_until THEN EXCLUDED.reason
                        ELSE public.api_rate_limits.reason
                      END,
                      updated_at = now()
                RETURNING provider,
                          cooldown_until::text,
                          reason,
                          GREATEST(0, EXTRACT(EPOCH FROM (cooldown_until - now())))::float
                """,
                (provider, secs, reason),
            )
            prov, until_txt, winning_reason, remaining = cur.fetchone()
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {
        "provider": prov,
        "cooldown_until": until_txt,
        "reason": winning_reason,
        "remaining_seconds": float(remaining),
    }


def defer_investigation_job_for_rate_limit(
    conn: Any,
    *,
    job_id: int,
    worker_id: str,
    claim_token: str,
    retry_after_seconds: float,
    reason: str,
    provider: str = "groq",
    dagster_run_id: str | None = None,
) -> dict[str, Any]:
    """Atomically record shared cooldown, release worker lease, set next_attempt_at, and preserve retry budget."""
    secs = max(1.0, float(retry_after_seconds))
    with conn.cursor() as cur:
        cur.execute("BEGIN")
        try:
            cur.execute(
                """
                SELECT status, worker_id, claim_token, attempt_count, max_attempts, exception_id
                  FROM public.investigation_jobs
                 WHERE id = %s
                   FOR UPDATE
                """,
                (job_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError(f"Job {job_id} not found")
            status, db_worker, db_token, attempts, max_attempts, exc_id = row
            if status != "claimed" or db_worker != worker_id or db_token != claim_token:
                raise RuntimeError(f"Stale worker deferral rejected for job {job_id}")

            cur.execute(
                """
                INSERT INTO public.api_rate_limits (provider, cooldown_until, reason, updated_at)
                VALUES (%s, now() + make_interval(secs => %s), %s, now())
                ON CONFLICT (provider) DO UPDATE
                  SET cooldown_until = GREATEST(public.api_rate_limits.cooldown_until, EXCLUDED.cooldown_until),
                      reason = CASE
                        WHEN EXCLUDED.cooldown_until >= public.api_rate_limits.cooldown_until THEN EXCLUDED.reason
                        ELSE public.api_rate_limits.reason
                      END,
                      updated_at = now()
                RETURNING cooldown_until::text
                """,
                (provider, secs, reason),
            )
            cooldown_until = cur.fetchone()[0]

            # Refund the claim's attempt_count increment so rate-limit deferrals do not consume failure retries.
            cur.execute(
                """
                UPDATE public.investigation_jobs
                   SET status = 'queued',
                       worker_id = NULL,
                       claim_token = NULL,
                       lease_expires_at = NULL,
                       attempt_count = GREATEST(0, attempt_count - 1),
                       next_attempt_at = %s::timestamptz,
                       dagster_run_id = COALESCE(%s, dagster_run_id),
                       failure_reason = %s,
                       updated_at = now()
                 WHERE id = %s
                RETURNING attempt_count
                """,
                (cooldown_until, dagster_run_id, reason, job_id),
            )
            new_attempts = cur.fetchone()[0]

            cur.execute(
                """
                UPDATE public.exceptions
                   SET investigation_status = CASE
                         WHEN investigation_status = 'approved' THEN 'approved'
                         ELSE 'waiting_for_ai_capacity'
                       END,
                       updated_at = now()
                 WHERE id = %s
                """,
                (exc_id,),
            )

            cur.execute(
                """
                INSERT INTO public.audit_history (exception_id, event_type, actor, payload)
                VALUES (%s, 'investigation_job_rate_limit_deferred', %s, %s::jsonb)
                """,
                (
                    exc_id,
                    f"worker:{worker_id}",
                    json.dumps({
                        "job_id": job_id,
                        "provider": provider,
                        "cooldown_until": cooldown_until,
                        "retry_after_seconds": secs,
                        "attempt_count": new_attempts,
                        "reason": reason,
                    }),
                ),
            )
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    return {
        "job_id": job_id,
        "job_status": "queued",
        "investigation_status": "waiting_for_ai_capacity",
        "next_attempt_at": cooldown_until,
        "attempt_count": new_attempts,
        "max_attempts": max_attempts,
    }


def assess_open_visitor_comments(
    conn: Any,
    *,
    exception_id: int,
    max_comments: int = 3,
) -> list[dict[str, Any]]:
    """Assess unanswered top-level visitor comments against trusted SEC evidence and post an explanatory AI reply."""
    from ai_investigation_prototype import (
        DEFAULT_GROQ_MODEL,
        GroqHttpError,
        _post_with_413_reduction,
        load_groq_config,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT d.id, d.resolution_id, d.author_email, d.reason, d.supporting_evidence_refs
              FROM public.exception_disputes d
             WHERE d.exception_id = %s
               AND d.parent_id IS NULL
               AND d.status = 'open'
               AND NOT EXISTS (
                 SELECT 1 FROM public.exception_disputes c
                  WHERE c.parent_id = d.id AND c.author_email = 'ai-verifier@filingsignal'
               )
             ORDER BY d.id ASC
             LIMIT %s
            """,
            (exception_id, max(1, min(5, int(max_comments)))),
        )
        pending_comments = cur.fetchall()
    if not pending_comments:
        return []

    cooldown = get_api_rate_limit_cooldown(conn, provider="groq")
    if cooldown and cooldown["remaining_seconds"] > 0:
        return []

    try:
        api_key, model = load_groq_config()
    except Exception:
        return []

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT e.cik, e.accession, e.period_end::text, e.metric, e.investigation_status,
                   r.verified_value_usd_m::text, r.reconciliation_basis, r.explanation
              FROM public.exceptions e
              LEFT JOIN LATERAL (
                SELECT verified_value_usd_m, reconciliation_basis, explanation
                  FROM public.resolutions r2
                 WHERE r2.exception_id = e.id
                 ORDER BY r2.id DESC LIMIT 1
              ) r ON true
             WHERE e.id = %s
            """,
            (exception_id,),
        )
        exc_meta = cur.fetchone()
        cur.execute(
            """
            SELECT concept, value::text, unit, dimensions, source_ref
              FROM public.evidence
             WHERE exception_id = %s
             ORDER BY id ASC
             LIMIT 8
            """,
            (exception_id,),
        )
        ev_rows = [
            {"concept": r[0], "val": r[1], "unit": r[2], "dim": r[3], "ref": r[4]}
            for r in cur.fetchall()
        ]

    if exc_meta is None:
        return []

    posted: list[dict[str, Any]] = []
    for comment_id, resolution_id, author_email, reason, refs_json in pending_comments:
        prompt_payload = {
            "cik": exc_meta[0],
            "accession": exc_meta[1],
            "period_end": exc_meta[2],
            "metric": exc_meta[3],
            "status": exc_meta[4],
            "verified_value_usd_m": exc_meta[5],
            "basis": exc_meta[6],
            "current_explanation": (exc_meta[7] or "")[:400],
            "trusted_evidence": ev_rows[:8],
            "visitor_claim": str(reason or "")[:800],
            "visitor_refs": refs_json if isinstance(refs_json, list) else [],
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "You are FilingSignal's read-only financial verification assistant. "
                    "Assess the visitor's comment strictly against the provided SEC evidence and US GAAP definitions. "
                    "Never invent numbers or alter verified values. Respond ONLY with JSON: "
                    '{"reply": "2-4 sentence plain-English explanation citing the SEC evidence", "supported_challenge": true|false}.'
                ),
            },
            {"role": "user", "content": json.dumps(prompt_payload, default=str)},
        ]
        try:
            raw = _post_with_413_reduction(
                lambda lvl: {
                    "model": model or DEFAULT_GROQ_MODEL,
                    "temperature": 0,
                    "max_tokens": 300,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        messages[0],
                        {"role": "user", "content": json.dumps({**prompt_payload, "trusted_evidence": ev_rows[: max(2, 8 - lvl * 3)]}, default=str)},
                    ],
                },
                api_key,
                max_retries=1,
            )
            content = raw["choices"][0]["message"]["content"]
            parsed = json.loads(content) if isinstance(content, str) else {}
            reply_text = str(parsed.get("reply") or "").strip()[:1800]
            supported = bool(parsed.get("supported_challenge"))
        except GroqHttpError as gerr:
            if gerr.status_code == 429:
                record_api_rate_limit_cooldown(
                    conn,
                    provider="groq",
                    retry_after_seconds=gerr.retry_after_seconds or 60.0,
                    reason="Groq rate limit during visitor comment assessment",
                )
            break
        except Exception:
            continue

        if not reply_text:
            continue

        with conn.cursor() as cur:
            cur.execute("BEGIN")
            try:
                cur.execute(
                    """
                    INSERT INTO public.exception_disputes (
                      exception_id, resolution_id, parent_id, author_email, reason, supporting_evidence_refs, status
                    )
                    VALUES (%s, %s, %s, 'ai-verifier@filingsignal', %s, %s::jsonb, 'comment')
                    RETURNING id
                    """,
                    (exception_id, resolution_id, comment_id, reply_text, json.dumps([r["ref"] for r in ev_rows[:3]])),
                )
                reply_id = cur.fetchone()[0]
                cur.execute(
                    """
                    UPDATE public.exception_disputes
                       SET status = %s
                     WHERE id = %s AND status = 'open'
                    """,
                    ("reinvestigating" if supported else "resolved", comment_id),
                )
                cur.execute(
                    """
                    INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
                    VALUES (%s, %s, 'ai_discussion_reply_posted', 'ai-verifier@filingsignal', %s::jsonb)
                    """,
                    (
                        exception_id,
                        resolution_id,
                        json.dumps({
                            "comment_id": comment_id,
                            "reply_id": reply_id,
                            "supported_challenge": supported,
                            "author_email": author_email,
                        }),
                    ),
                )
                cur.execute("COMMIT")
                posted.append({"comment_id": comment_id, "reply_id": reply_id, "supported_challenge": supported})
            except Exception:
                cur.execute("ROLLBACK")
                raise
    return posted


def resume_deferred_comment_assessments(
    conn: Any,
    *,
    max_comments: int = 3,
) -> int:
    """Resume any open visitor comments awaiting AI assessment while respecting Groq cooldowns."""
    if max_comments <= 0:
        return 0
    cooldown = get_api_rate_limit_cooldown(conn, provider="groq")
    if cooldown and cooldown["remaining_seconds"] > 0:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT d.exception_id
              FROM public.exception_disputes d
             WHERE d.parent_id IS NULL
               AND d.status = 'open'
               AND NOT EXISTS (
                 SELECT 1 FROM public.exception_disputes c
                  WHERE c.parent_id = d.id AND c.author_email = 'ai-verifier@filingsignal'
               )
             ORDER BY d.exception_id ASC
             LIMIT %s
            """,
            (max_comments,),
        )
        exc_ids = [r[0] for r in cur.fetchall()]
    if not exc_ids:
        return 0
    total_posted = 0
    for exc_id in exc_ids:
        rem = max_comments - total_posted
        if rem <= 0:
            break
        cooldown = get_api_rate_limit_cooldown(conn, provider="groq")
        if cooldown and cooldown["remaining_seconds"] > 0:
            break
        replies = assess_open_visitor_comments(conn, exception_id=exc_id, max_comments=rem)
        total_posted += len(replies)
    return total_posted


def run_claimed_job_with_dagster(
    conn: Any,
    job_info: dict[str, Any],
    *,
    fsds_dir: str = "",
    record_json: str = "",
    mock_ai_response_json: str = "",
) -> dict[str, Any]:
    """Execute a claimed job through Dagster (no Dagster-level retry multiplication) and persist."""
    from dagster_investigation import investigate_queued_job

    cooldown = get_api_rate_limit_cooldown(conn, provider="groq")
    cfg = {
        "ops": {
            "load_exception_target": {
                "config": {
                    "cik": job_info["cik"],
                    "accession": job_info["accession"],
                    "period_end": job_info["period_end"],
                    "metric": job_info["metric"],
                    "quarter": job_info["fiscal_quarter"] or 4,
                    "fsds_dir": fsds_dir,
                    "record_json": record_json,
                    "mock_ai_response_json": mock_ai_response_json,
                    "ai_cooldown_seconds": cooldown["remaining_seconds"] if cooldown else 0.0,
                }
            }
        }
    }
    try:
        res = investigate_queued_job.execute_in_process(run_config=cfg)
        if not res.success:
            raise RuntimeError("Dagster queued job execution failed")
        summary = res.output_for_node("verify_and_record_outcome")
        bundle = res.output_for_node("retrieve_trusted_evidence_no_retry")
        completed = complete_investigation_job(
            conn,
            job_id=job_info["job_id"],
            worker_id=job_info["worker_id"],
            claim_token=job_info["claim_token"],
            dagster_run_id=res.run_id,
            summary=summary,
            evidence_items=bundle["evidence"],
            disclosure_facts=summary.get("disclosure_facts"),
            cik=job_info["cik"],
            fiscal_year=job_info["fiscal_year"],
            fiscal_quarter=job_info["fiscal_quarter"],
            filing_version_id=job_info["filing_version_id"],
            source_run_id=job_info["source_run_id"],
        )
        try:
            replies = assess_open_visitor_comments(conn, exception_id=job_info["exception_id"])
            if replies:
                completed["ai_discussion_replies"] = replies
        except Exception:
            pass
        return completed
    except Exception as exc:
        if "Stale worker" in str(exc):
            raise
        m = re.search(r"RATE_LIMIT_DEFERRED:([0-9.]+):([^\n]*)", str(exc))
        if m:
            return defer_investigation_job_for_rate_limit(
                conn,
                job_id=job_info["job_id"],
                worker_id=job_info["worker_id"],
                claim_token=job_info["claim_token"],
                retry_after_seconds=float(m.group(1)),
                reason=m.group(2).strip() or "Groq rate limit cooldown",
            )
        return fail_investigation_job(
            conn,
            job_id=job_info["job_id"],
            worker_id=job_info["worker_id"],
            claim_token=job_info["claim_token"],
            reason=str(exc),
        )
