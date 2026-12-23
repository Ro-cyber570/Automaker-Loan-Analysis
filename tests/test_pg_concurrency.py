"""Genuine multi-session PostgreSQL concurrency tests for FilingSignal v2.

Skipped automatically unless TEST_POSTGRES_URL is set to a disposable staging/local
PostgreSQL database (never set TEST_POSTGRES_URL to production Neon).
"""

import os
from pathlib import Path
import sys
import threading
import unittest
import uuid

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
BASE_MIGRATIONS = Path(__file__).resolve().parents[1] / "sql" / "migrations.sql"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from exception_persistence import apply_migrations, persist_investigation_outcome, record_human_decision
from investigation_queue import (
    claim_next_investigation_job,
    enqueue_investigation_job,
    record_api_rate_limit_cooldown,
)

TEST_POSTGRES_URL = os.getenv("TEST_POSTGRES_URL", "").strip()


@unittest.skipUnless(
    TEST_POSTGRES_URL and psycopg is not None,
    "Set TEST_POSTGRES_URL to a disposable PostgreSQL instance (with psycopg) to run multi-session concurrency tests.",
)
class MultiSessionPostgresConcurrencyTests(unittest.TestCase):
    """Verifies row-level locking, SKIP LOCKED, unique partial indexes, and cooldown monotonicity across real DB sessions."""

    @classmethod
    def setUpClass(cls):
        with psycopg.connect(TEST_POSTGRES_URL) as conn:
            base_sql = BASE_MIGRATIONS.read_text(encoding="utf-8")
            cqf_start = base_sql.index("CREATE TABLE IF NOT EXISTS public.company_quarterly_facts")
            cqf_end = base_sql.index("CREATE TABLE IF NOT EXISTS public.company_filing_versions")
            with conn.cursor() as cur:
                cur.execute(base_sql[cqf_start:cqf_end])
            conn.commit()
            apply_migrations(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE public.investigation_jobs SET status = 'failed', failure_reason = 'prior test cleanup' WHERE status IN ('queued', 'claimed')"
                )
            conn.commit()

    def setUp(self):
        self.cik = f"{uuid.uuid4().int % 10_000_000_000:010d}"
        self.accession = f"{self.cik}-26-000001"
        self.period_end = "2026-03-31"
        self.source_run_id = 9001
        with psycopg.connect(TEST_POSTGRES_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.company_quarterly_facts (
                      cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
                      accession, filing_date, filing_url, cash_usd_m, current_debt_usd_m,
                      data_status, source_run_id
                    )
                    VALUES (%s, 'CONCURRENCY TEST CORP', '3711', 'Automakers', 2026, 1, %s,
                            %s, '2026-05-01', 'https://www.sec.gov/example', 100.0, NULL,
                            'review', %s)
                    ON CONFLICT (cik, fiscal_year, fiscal_quarter) DO UPDATE
                      SET accession = EXCLUDED.accession, source_run_id = EXCLUDED.source_run_id
                    """,
                    (self.cik, self.period_end, self.accession, self.source_run_id),
                )
            conn.commit()

    def tearDown(self):
        with psycopg.connect(TEST_POSTGRES_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.investigation_jobs
                       SET status = 'failed',
                           failure_reason = 'concurrency test cleanup'
                     WHERE status IN ('queued', 'claimed')
                       AND exception_id IN (SELECT id FROM public.exceptions WHERE cik = %s)
                    """,
                    (self.cik,),
                )
                cur.execute(
                    "DELETE FROM public.company_quarterly_facts WHERE cik = %s AND company = 'CONCURRENCY TEST CORP'",
                    (self.cik,),
                )
            conn.commit()

    def test_concurrent_enqueue_deduplicates_across_sessions(self):
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker(actor: str):
            try:
                with psycopg.connect(TEST_POSTGRES_URL) as conn:
                    barrier.wait(timeout=10)
                    res = enqueue_investigation_job(
                        conn,
                        cik=self.cik,
                        accession=self.accession,
                        period_end=self.period_end,
                        metric="current_debt_usd_m",
                        fiscal_year=2026,
                        fiscal_quarter=1,
                        requested_by=actor,
                    )
                    results.append(res)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=("admin-1",))
        t2 = threading.Thread(target=worker, args=("admin-2",))
        t1.start(); t2.start()
        t1.join(timeout=15); t2.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(len({r["job_id"] for r in results}), 1)
        self.assertEqual(sorted(r["deduplicated"] for r in results), [False, True])

    def test_concurrent_claim_skip_locked_claims_at_most_once(self):
        with psycopg.connect(TEST_POSTGRES_URL) as conn:
            enqueue_investigation_job(
                conn,
                cik=self.cik,
                accession=self.accession,
                period_end=self.period_end,
                metric="current_debt_usd_m",
                fiscal_year=2026,
                fiscal_quarter=1,
            )
        barrier = threading.Barrier(2)
        claims = []

        def worker(worker_id: str):
            with psycopg.connect(TEST_POSTGRES_URL) as conn:
                barrier.wait(timeout=10)
                claims.append(claim_next_investigation_job(conn, worker_id=worker_id, lease_seconds=60))

        t1 = threading.Thread(target=worker, args=("worker-a",))
        t2 = threading.Thread(target=worker, args=("worker-b",))
        t1.start(); t2.start()
        t1.join(timeout=15); t2.join(timeout=15)

        non_null = [c for c in claims if c is not None]
        self.assertGreaterEqual(len(non_null), 1)
        self.assertEqual(len({c["job_id"] for c in non_null if c["cik"] == self.cik}), 1)

    def test_concurrent_approve_resolution_allows_single_winner(self):
        summary = {
            "accession": self.accession,
            "period_end": self.period_end,
            "metric": "current_debt_usd_m",
            "final_decision": "accept_deterministic",
            "value_usd_m": 42.5,
            "basis": "consolidated_current_debt",
            "resolution_path": "deterministic",
            "proposal": {"status": "deterministic_resolved", "proposed_value": 42.5, "evidence_ids": ["ev1"]},
            "verification": {"reconciliation_basis": "consolidated_current_debt", "rule_id": "CD_DIRECT_001", "rule_version": "1.0.0"},
        }
        with psycopg.connect(TEST_POSTGRES_URL) as conn:
            persisted = persist_investigation_outcome(
                conn,
                summary,
                evidence_items={
                    "ev1": {
                        "cik": self.cik,
                        "accession": self.accession,
                        "period_end": self.period_end,
                        "concept": "DebtCurrent",
                        "taxonomy_version": "us-gaap/2025",
                        "value": 42500000,
                        "unit": "USD",
                        "scale": 1,
                    }
                },
                cik=self.cik,
                fiscal_year=2026,
                fiscal_quarter=1,
                source_run_id=self.source_run_id,
            )

        barrier = threading.Barrier(2)
        outcomes = []
        failures = []

        def approve_worker(reviewer: str):
            try:
                with psycopg.connect(TEST_POSTGRES_URL) as conn:
                    barrier.wait(timeout=10)
                    outcomes.append(
                        record_human_decision(
                            conn,
                            exception_id=persisted["exception_id"],
                            resolution_id=persisted["resolution_id"],
                            approved=True,
                            reviewer=reviewer,
                            note="concurrent approval check",
                        )
                    )
            except Exception as exc:
                failures.append(str(exc))

        t1 = threading.Thread(target=approve_worker, args=("reviewer-1",))
        t2 = threading.Thread(target=approve_worker, args=("reviewer-2",))
        t1.start(); t2.start()
        t1.join(timeout=15); t2.join(timeout=15)

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(len(failures), 1)

    def test_concurrent_rate_limit_cooldown_is_monotonic(self):
        provider = f"groq_test_{uuid.uuid4().hex[:8]}"

        def run_race(pair: list[tuple[int, str]]):
            barrier = threading.Barrier(2)
            errors = []
            results = []

            def set_cooldown(seconds: int, reason: str):
                try:
                    with psycopg.connect(TEST_POSTGRES_URL) as conn:
                        barrier.wait(timeout=20)
                        results.append(
                            record_api_rate_limit_cooldown(
                                conn, provider=provider, retry_after_seconds=seconds, reason=reason
                            )
                        )
                except Exception as exc:  # pragma: no cover
                    errors.append(repr(exc))

            threads = [threading.Thread(target=set_cooldown, args=item) for item in pair]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)

        try:
            # 1. Simultaneous first-time inserts (row does not exist yet)
            run_race([(120, "long_tpm_wait"), (5, "short_wait")])
            with psycopg.connect(TEST_POSTGRES_URL) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT EXTRACT(EPOCH FROM (cooldown_until - now())), reason FROM public.api_rate_limits WHERE provider = %s",
                        (provider,),
                    )
                    row = cur.fetchone()
                    self.assertIsNotNone(row)
                    self.assertGreater(float(row[0]), 60.0)
                    self.assertEqual(row[1], "long_tpm_wait")

            # 2. Simultaneous existing-row updates (monotonic extension & reason preservation)
            run_race([(10, "shorter_wait"), (240, "extended_tpm_wait")])
            with psycopg.connect(TEST_POSTGRES_URL) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT EXTRACT(EPOCH FROM (cooldown_until - now())), reason FROM public.api_rate_limits WHERE provider = %s",
                        (provider,),
                    )
                    row = cur.fetchone()
                    self.assertIsNotNone(row)
                    self.assertGreater(float(row[0]), 180.0)
                    self.assertEqual(row[1], "extended_tpm_wait")
        finally:
            with psycopg.connect(TEST_POSTGRES_URL) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM public.api_rate_limits WHERE provider = %s", (provider,))
                conn.commit()


if __name__ == "__main__":
    unittest.main()
