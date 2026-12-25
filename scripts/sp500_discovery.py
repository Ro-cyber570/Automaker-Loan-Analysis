"""Incremental S&P 500 filing discovery worker with checkpointing & atomic PostgreSQL job leases."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import sys
from typing import Any
import uuid

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ingest_company as ic
from sec_client import DEFAULT_CACHE_DIR, fetch_json


def discover_new_filings(
    conn: Any,
    *,
    run_id: str,
    user_agent: str,
    lookback_days: int = 14,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    limit_ciks: int | None = None,
    submissions_override: dict[str, dict[str, Any]] | None = None,
    only_ciks: list[str] | None = None,
    interrupt_after_ciks: int | None = None,
    stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Scan active S&P 500 registry for unseen 10-K/10-Q/amendment accessions with checkpoint resume."""
    today = date.today()
    window_start = today - timedelta(days=lookback_days)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT last_completed_cik, scanned_count, discovered_count, status
              FROM public.sp500_discovery_checkpoints
             WHERE run_id = %s
            """,
            (run_id,),
        )
        cp = cur.fetchone()
        if cp and cp[3] == "completed":
            return {"run_id": run_id, "resumed": True, "already_completed": True, "scanned": cp[1], "discovered": cp[2]}

        last_cik = cp[0] if cp else ""
        scanned = cp[1] if cp else 0
        discovered = cp[2] if cp else 0

        cur.execute(
            """
            INSERT INTO public.sp500_discovery_checkpoints (
              run_id, last_completed_cik, window_start, window_end, scanned_count, discovered_count, status
            ) VALUES (%s, %s, %s, %s, %s, %s, 'in_progress')
            ON CONFLICT (run_id) DO UPDATE SET status = 'in_progress', updated_at = now()
            """,
            (run_id, last_cik, window_start, today, scanned, discovered),
        )

        if only_ciks:
            ciks = [c.zfill(10) for c in only_ciks]
        else:
            cur.execute(
                """
                SELECT cik
                  FROM public.company_registry
                 WHERE membership_status = 'active'
                   AND cik > %s
                 ORDER BY cik ASC
                """,
                (last_cik,),
            )
            ciks = [r[0] for r in cur.fetchall()]
    conn.commit()

    if limit_ciks is not None:
        ciks = ciks[:limit_ciks]

    processed_this_call = 0
    for cik in ciks:
        if submissions_override and cik in submissions_override:
            submissions = submissions_override[cik]
        else:
            submissions, _ = fetch_json(
                f"https://data.sec.gov/submissions/CIK{cik}.json",
                user_agent=user_agent,
                cache_dir=cache_dir,
                cache_ttl_seconds=900.0,
                stats=stats,
            )

        recent = ic._extract_recent_filings(submissions)
        candidates = [
            f for f in recent
            if date.fromisoformat(f["filing_date"]) >= window_start
        ]

        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT accession FROM public.company_filing_versions WHERE cik = %s",
                (cik,),
            )
            known = {r[0] for r in cur.fetchall()}

            for f in candidates:
                if f["accession"] in known:
                    continue
                cur.execute(
                    """
                    INSERT INTO public.sp500_ingestion_jobs (
                      cik, accession, form, filing_date, period_end, status
                    ) VALUES (%s, %s, %s, %s::date, %s::date, 'queued')
                    ON CONFLICT (cik, accession) WHERE status IN ('queued', 'claimed', 'succeeded') DO NOTHING
                    """,
                    (cik, f["accession"], f["form"], f["filing_date"], f["period_end"]),
                )
                discovered += cur.rowcount

            scanned += 1
            cur.execute(
                """
                UPDATE public.sp500_discovery_checkpoints
                   SET last_completed_cik = %s,
                       scanned_count = %s,
                       discovered_count = %s,
                       updated_at = now()
                 WHERE run_id = %s
                """,
                (cik, scanned, discovered, run_id),
            )
        conn.commit()

        processed_this_call += 1
        if interrupt_after_ciks is not None and processed_this_call >= interrupt_after_ciks:
            return {"run_id": run_id, "interrupted": True, "last_completed_cik": cik, "scanned": scanned, "discovered": discovered}

    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.sp500_discovery_checkpoints
               SET status = 'completed', updated_at = now()
             WHERE run_id = %s
            """,
            (run_id,),
        )
    conn.commit()
    return {"run_id": run_id, "completed": True, "scanned": scanned, "discovered": discovered}


def claim_next_sp500_job(conn: Any, *, worker_id: str, lease_seconds: int = 300) -> dict[str, Any] | None:
    """Atomically claim one queued or expired-lease S&P 500 ingestion job."""
    claim_token = str(uuid.uuid4())
    with conn.cursor() as cur:
        cur.execute(
            """
            WITH candidate AS (
              SELECT id
                FROM public.sp500_ingestion_jobs
               WHERE (
                       status = 'queued'
                       AND (next_attempt_at IS NULL OR next_attempt_at <= now())
                     )
                  OR (
                       status = 'claimed'
                       AND lease_expires_at IS NOT NULL
                       AND lease_expires_at < now()
                     )
               ORDER BY id ASC
               LIMIT 1
               FOR UPDATE SKIP LOCKED
            )
            UPDATE public.sp500_ingestion_jobs j
               SET status = 'claimed',
                   worker_id = %s,
                   claim_token = %s,
                   heartbeat_at = now(),
                   lease_expires_at = now() + make_interval(secs => %s),
                   attempt_count = j.attempt_count + 1,
                   updated_at = now()
              FROM candidate
             WHERE j.id = candidate.id
            RETURNING j.id, j.cik, j.accession, j.form, j.filing_date::text, j.period_end::text, j.attempt_count, j.max_attempts
            """,
            (worker_id, claim_token, lease_seconds),
        )
        row = cur.fetchone()
    conn.commit()
    if not row:
        return None
    return {
        "job_id": row[0],
        "cik": row[1],
        "accession": row[2],
        "form": row[3],
        "filing_date": row[4],
        "period_end": row[5],
        "attempt_count": row[6],
        "max_attempts": row[7],
        "claim_token": claim_token,
    }


def complete_sp500_job(conn: Any, *, job_id: int, worker_id: str, claim_token: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.sp500_ingestion_jobs
               SET status = 'succeeded', updated_at = now()
             WHERE id = %s AND worker_id = %s AND claim_token = %s AND status = 'claimed'
            """,
            (job_id, worker_id, claim_token),
        )
        ok = cur.rowcount == 1
    conn.commit()
    return ok


def fail_sp500_job(conn: Any, *, job_id: int, worker_id: str, claim_token: str, reason: str) -> str:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.sp500_ingestion_jobs
               SET status = CASE WHEN attempt_count >= max_attempts THEN 'dead_letter' ELSE 'queued' END,
                   failure_reason = %s,
                   next_attempt_at = CASE WHEN attempt_count >= max_attempts THEN NULL ELSE now() + interval '30 seconds' END,
                   updated_at = now()
             WHERE id = %s AND worker_id = %s AND claim_token = %s AND status = 'claimed'
            RETURNING status
            """,
            (reason[:500], job_id, worker_id, claim_token),
        )
        row = cur.fetchone()
    conn.commit()
    return row[0] if row else ""


def run_incremental_cycle(
    dsn: str,
    *,
    user_agent: str,
    lookback_days: int = 14,
    start_year: int = 2021,
    end_year: int | None = None,
    max_jobs: int = 50,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Discover new S&P 500 10-K/10-Q/amendment filings and process queued jobs without Groq calls."""
    import os
    import socket
    import psycopg
    import sp500_ingest

    resolved_end_year = end_year or date.today().year
    resolved_run_id = run_id or f"inc-{date.today().isoformat()}-{uuid.uuid4().hex[:8]}"
    worker_id = f"{socket.gethostname()}-{os.getpid()}"

    with psycopg.connect(dsn, sslmode="require") as conn:
        discovery = discover_new_filings(
            conn,
            run_id=resolved_run_id,
            user_agent=user_agent,
            lookback_days=lookback_days,
        )

    processed = 0
    succeeded = 0
    failed = 0
    while processed < max_jobs:
        with psycopg.connect(dsn, sslmode="require") as conn:
            job = claim_next_sp500_job(conn, worker_id=worker_id)
            if not job:
                break
            row = conn.execute(
                "SELECT sector_profile FROM public.company_registry WHERE cik = %s",
                (job["cik"],),
            ).fetchone()
            sector_profile = row[0] if row else "industrial"

        processed += 1
        try:
            sp500_ingest.ingest_sp500_company(
                dsn,
                cik=job["cik"],
                user_agent=user_agent,
                start_year=start_year,
                end_year=resolved_end_year,
                sector_profile=sector_profile,
            )
            with psycopg.connect(dsn, sslmode="require") as conn:
                complete_sp500_job(
                    conn,
                    job_id=job["id"],
                    worker_id=worker_id,
                    claim_token=job["claim_token"],
                )
            succeeded += 1
        except Exception as exc:
            with psycopg.connect(dsn, sslmode="require") as conn:
                fail_sp500_job(
                    conn,
                    job_id=job["id"],
                    worker_id=worker_id,
                    claim_token=job["claim_token"],
                    reason=str(exc),
                )
            failed += 1

    det_summary = None
    stmt_summary = None
    if succeeded > 0:
        import batch_investigate
        det_summary = batch_investigate.run_deterministic_batch(dsn, user_agent=user_agent, limit=250)
        stmt_summary = batch_investigate.run_statement_aware_batch(dsn, user_agent=user_agent, limit=100)

    return {
        "discovery": discovery,
        "jobs_processed": processed,
        "jobs_succeeded": succeeded,
        "jobs_failed": failed,
        "deterministic_recovery": det_summary,
        "statement_aware_recovery": stmt_summary,
    }


def main() -> None:
    import argparse
    import json
    import os

    parser = argparse.ArgumentParser(description="Incremental S&P 500 SEC filing discovery and ingestion")
    parser.add_argument("--dsn", default=os.environ.get("NEON_DATABASE_URL", ""))
    parser.add_argument("--user-agent", default=os.environ.get("SEC_USER_AGENT", "FilingSignal/2.1 contact@filingsignal.local"))
    parser.add_argument("--lookback-days", type=int, default=14)
    parser.add_argument("--start-year", type=int, default=2021)
    parser.add_argument("--end-year", type=int, default=date.today().year)
    parser.add_argument("--max-jobs", type=int, default=50)
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    if not args.dsn:
        raise SystemExit("NEON_DATABASE_URL or --dsn is required")

    result = run_incremental_cycle(
        args.dsn,
        user_agent=args.user_agent,
        lookback_days=args.lookback_days,
        start_year=args.start_year,
        end_year=args.end_year,
        max_jobs=args.max_jobs,
        run_id=args.run_id,
    )
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
