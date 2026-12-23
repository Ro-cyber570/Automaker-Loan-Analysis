"""Tests for persistent PostgreSQL investigation_jobs queue integrated with Dagster."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
TESTS_DIR = Path(__file__).resolve().parent
BASE_MIGRATIONS = Path(__file__).resolve().parents[1] / "sql" / "migrations.sql"
FORD_FSDS_DIR = REPO_ROOT / "FilingSignal-Debug-8fe1ad7" / "sector-march-reconstruction"

for p in (str(SCRIPTS_DIR), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from exception_persistence import apply_migrations
from investigation_queue import (
    claim_next_investigation_job,
    complete_investigation_job,
    defer_investigation_job_for_rate_limit,
    enqueue_investigation_job,
    fail_investigation_job,
    get_api_rate_limit_cooldown,
    heartbeat_investigation_job,
    import_recovery_queue_tickets,
    record_api_rate_limit_cooldown,
    run_claimed_job_with_dagster,
    run_company_grouped_investigations,
)
from investigation_worker import run_worker_once
from test_exception_workflow import PGliteConnection


class InvestigationQueueTests(unittest.TestCase):
    def setUp(self):
        pg_bridge = REPO_ROOT / "FilingSignal-Debug-8fe1ad7" / "phase4" / "pg_bridge.mjs"
        if not pg_bridge.exists():
            self.skipTest("Local PGlite bridge not available in CI")
        self._tmp = tempfile.TemporaryDirectory()
        self.db_dir = Path(self._tmp.name) / "pgdata"
        self.conn = PGliteConnection(str(self.db_dir))
        base_sql = BASE_MIGRATIONS.read_text(encoding="utf-8")
        cqf_start = base_sql.index("CREATE TABLE IF NOT EXISTS public.company_quarterly_facts")
        cqf_end = base_sql.index("CREATE TABLE IF NOT EXISTS public.company_filing_versions")
        with self.conn.cursor() as cur:
            cur.execute(base_sql[cqf_start:cqf_end])
        apply_migrations(self.conn)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def test_duplicate_enqueue_prevented_and_skip_locked_claims_once(self):
        j1 = enqueue_investigation_job(
            self.conn, cik="0000037996", accession="0000037996-26-000086",
            period_end="2026-03-31", metric="current_debt_usd_m", fiscal_quarter=1, requested_by="admin-a",
        )
        self.assertFalse(j1["deduplicated"])
        j2 = enqueue_investigation_job(
            self.conn, cik="0000037996", accession="0000037996-26-000086",
            period_end="2026-03-31", metric="current_debt_usd_m", fiscal_quarter=1, requested_by="admin-b",
        )
        self.assertTrue(j2["deduplicated"])
        self.assertEqual(j1["job_id"], j2["job_id"])

        c1 = claim_next_investigation_job(self.conn, worker_id="worker-1", lease_seconds=60)
        self.assertIsNotNone(c1)
        self.assertEqual(c1["attempt_count"], 1)
        # Second worker gets None because the only job is claimed
        c2 = claim_next_investigation_job(self.conn, worker_id="worker-2", lease_seconds=60)
        self.assertIsNone(c2)

    def test_worker_crash_lease_expiry_reclaim_and_stale_write_rejected(self):
        enqueue_investigation_job(
            self.conn, cik="0000037996", accession="0000037996-26-000086",
            period_end="2026-03-31", metric="current_debt_usd_m", fiscal_quarter=1,
        )
        claim1 = claim_next_investigation_job(self.conn, worker_id="worker-1", lease_seconds=60)
        self.assertTrue(heartbeat_investigation_job(self.conn, job_id=claim1["job_id"], worker_id="worker-1", claim_token=claim1["claim_token"]))

        # Simulate worker-1 crash & lease expiry
        with self.conn.cursor() as cur:
            cur.execute("UPDATE public.investigation_jobs SET lease_expires_at = now() - interval '10 seconds' WHERE id = %s", (claim1["job_id"],))

        claim2 = claim_next_investigation_job(self.conn, worker_id="worker-2", lease_seconds=60)
        self.assertIsNotNone(claim2)
        self.assertEqual(claim2["attempt_count"], 2)
        self.assertNotEqual(claim1["claim_token"], claim2["claim_token"])

        # Stale worker-1 cannot heartbeat or persist outcomes
        self.assertFalse(heartbeat_investigation_job(self.conn, job_id=claim1["job_id"], worker_id="worker-1", claim_token=claim1["claim_token"]))
        with self.assertRaises(RuntimeError) as err:
            complete_investigation_job(
                self.conn,
                job_id=claim1["job_id"], worker_id="worker-1", claim_token=claim1["claim_token"],
                dagster_run_id="stale-run", summary={"accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m", "final_decision": "accept_deterministic", "value_usd_m": "50791"},
                cik="0000037996",
            )
        self.assertIn("Stale worker", str(err.exception))

    def test_max_3_attempts_bounded_without_retry_storm(self):
        j = enqueue_investigation_job(
            self.conn, cik="0000075362", accession="0001193125-26-057025",
            period_end="2025-12-31", metric="current_debt_usd_m", fiscal_quarter=4, max_attempts=3,
        )
        for attempt in (1, 2, 3):
            c = claim_next_investigation_job(self.conn, worker_id=f"w-{attempt}", lease_seconds=60)
            self.assertEqual(c["attempt_count"], attempt)
            res = fail_investigation_job(
                self.conn, job_id=j["job_id"], worker_id=f"w-{attempt}", claim_token=c["claim_token"], reason=f"err {attempt}",
            )
            self.assertEqual(res["job_status"], "queued" if attempt < 3 else "dead_letter")
        self.assertIsNone(claim_next_investigation_job(self.conn, worker_id="w-4", lease_seconds=60))

    def test_dagster_queued_job_persists_ford_and_preserves_paccar_abstention_without_retry(self):
        # 1. Ford 2026 Q1 -> Dagster deterministic resolution -> succeeded (awaiting_approval)
        enqueue_investigation_job(
            self.conn, cik="0000037996", accession="0000037996-26-000086",
            period_end="2026-03-31", metric="current_debt_usd_m", fiscal_quarter=1,
        )
        ford_claim = claim_next_investigation_job(self.conn, worker_id="w-ford")
        ford_out = run_claimed_job_with_dagster(self.conn, ford_claim, fsds_dir=str(FORD_FSDS_DIR))
        self.assertEqual(ford_out["job_status"], "succeeded")
        self.assertEqual(ford_out["approval_status"], "pending_human_approval")

        # 2. PACCAR 2025 Q4 -> abstained -> job succeeded without retry
        paccar_rec = {
            "cik": "0000075362", "adsh": "0001193125-26-057025", "period": "20251231",
            "lines": [{"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper", "report": "4", "line": "27"}],
            "facts": {},
            "scoped_facts": {"CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"]},
        }
        mock_ai = {
            "accession": "0001193125-26-057025", "period_end": "2025-12-31", "metric": "current_debt_usd_m",
            "scope": "consolidated", "status": "insufficient_evidence", "proposed_value": None, "units": "USD_M",
            "evidence_ids": ["0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0"],
            "explanation": "Financial Services segment only.",
        }
        enqueue_investigation_job(
            self.conn, cik="0000075362", accession="0001193125-26-057025",
            period_end="2025-12-31", metric="current_debt_usd_m", fiscal_quarter=4,
        )
        paccar_claim = claim_next_investigation_job(self.conn, worker_id="w-paccar")
        paccar_out = run_claimed_job_with_dagster(
            self.conn, paccar_claim, record_json=json.dumps(paccar_rec), mock_ai_response_json=json.dumps(mock_ai)
        )
        self.assertEqual(paccar_out["job_status"], "succeeded")
        self.assertEqual(paccar_out["approval_status"], "partial_unverified")
        self.assertIsNone(claim_next_investigation_job(self.conn, worker_id="w-next"))

    def test_expired_final_attempt_transitions_to_dead_letter(self):
        j = enqueue_investigation_job(
            self.conn, cik="0000075362", accession="0001193125-26-057025",
            period_end="2025-12-31", metric="current_debt_usd_m", fiscal_quarter=4, max_attempts=2,
        )
        c1 = claim_next_investigation_job(self.conn, worker_id="w1", lease_seconds=60)
        fail_investigation_job(self.conn, job_id=j["job_id"], worker_id="w1", claim_token=c1["claim_token"], reason="transient")
        c2 = claim_next_investigation_job(self.conn, worker_id="w2", lease_seconds=60)
        self.assertEqual(c2["attempt_count"], 2)  # final attempt
        # Worker crashes and lease expires on final attempt
        with self.conn.cursor() as cur:
            cur.execute("UPDATE public.investigation_jobs SET lease_expires_at = now() - interval '10 seconds' WHERE id = %s", (j["job_id"],))

        # Next claim call transitions the expired final-attempt job to dead_letter
        self.assertIsNone(claim_next_investigation_job(self.conn, worker_id="w3", lease_seconds=60))
        with self.conn.cursor() as cur:
            cur.execute("SELECT status, failure_reason FROM public.investigation_jobs WHERE id = %s", (j["job_id"],))
            status, reason = cur.fetchone()
            self.assertEqual(status, "dead_letter")
            self.assertIn("lease expired on final attempt", reason)

    def test_polling_worker_restarts_dagster_investigation_on_retry(self):
        j = enqueue_investigation_job(
            self.conn, cik="0000037996", accession="0000037996-26-000086",
            period_end="2026-03-31", metric="current_debt_usd_m", fiscal_quarter=1, max_attempts=2,
        )
        # Attempt 1 fails (e.g. malformed record_json), requeues
        r1 = run_worker_once(self.conn, worker_id="poll-1", record_json="{invalid")
        self.assertEqual(r1["job_status"], "queued")
        self.assertEqual(r1["attempt_count"], 1)

        # Attempt 2 restarts entire investigation with valid fsds_dir and gets a fresh Dagster run_id
        r2 = run_worker_once(self.conn, worker_id="poll-2", fsds_dir=str(FORD_FSDS_DIR))
        self.assertEqual(r2["job_status"], "succeeded")
        self.assertEqual(r2["approval_status"], "pending_human_approval")
        self.assertTrue(r2["dagster_run_id"])

    def test_api_error_is_never_recorded_as_succeeded_job(self):
        from ai_investigation_prototype import GroqInvestigationOutcome

        paccar_rec = {
            "cik": "0000075362", "adsh": "0001193125-26-057025", "period": "20251231",
            "lines": [{"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper", "report": "4", "line": "27"}],
            "facts": {},
            "scoped_facts": {"CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"]},
        }
        enqueue_investigation_job(
            self.conn, cik="0000075362", accession="0001193125-26-057025",
            period_end="2025-12-31", metric="current_debt_usd_m", fiscal_quarter=4, max_attempts=1,
        )
        err_outcome = GroqInvestigationOutcome(model="qwen/qwen3.8-27b", error="Groq HTTP 413: payload too large")
        with patch("dagster_investigation.investigate_with_tools", return_value=err_outcome):
            res = run_worker_once(self.conn, worker_id="w-err", record_json=json.dumps(paccar_rec))
        self.assertNotEqual(res["job_status"], "succeeded")
        self.assertEqual(res["job_status"], "dead_letter")

    def test_shared_cooldown_defers_ai_without_retry_loss_continues_deterministic_and_recovers(self):
        from ai_investigation_prototype import GroqInvestigationOutcome

        paccar_rec = {
            "cik": "0000075362", "adsh": "0001193125-26-057025", "period": "20251231",
            "lines": [{"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper", "report": "4", "line": "27"}],
            "facts": {},
            "scoped_facts": {"CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"]},
        }
        j_ai = enqueue_investigation_job(
            self.conn, cik="0000075362", accession="0001193125-26-057025",
            period_end="2025-12-31", metric="current_debt_usd_m", fiscal_quarter=4, max_attempts=3,
        )

        # 1. Worker 1 hits Groq 429 -> releases lease, sets next_attempt_at & api_rate_limits, preserves attempt_count=0
        err_429 = GroqInvestigationOutcome(model="qwen/qwen3.8-27b", error="Groq HTTP 429: rate limit", retry_after=45.0)
        with patch("dagster_investigation.investigate_with_tools", return_value=err_429):
            r1 = run_worker_once(self.conn, worker_id="w-1", record_json=json.dumps(paccar_rec))
        self.assertEqual(r1["job_status"], "queued")
        self.assertEqual(r1["investigation_status"], "waiting_for_ai_capacity")
        self.assertEqual(r1["attempt_count"], 0)
        self.assertIsNotNone(r1["next_attempt_at"])

        # Lease was released and job cannot be claimed while next_attempt_at > now()
        self.assertIsNone(claim_next_investigation_job(self.conn, worker_id="w-2"))
        cd = get_api_rate_limit_cooldown(self.conn, provider="groq")
        self.assertIsNotNone(cd)
        self.assertGreater(cd["remaining_seconds"], 10.0)

        # Shorter cooldown update does not shrink existing shared cooldown (GREATEST)
        cd2 = record_api_rate_limit_cooldown(self.conn, provider="groq", retry_after_seconds=5.0, reason="shorter")
        self.assertGreater(cd2["remaining_seconds"], 10.0)

        # 2. Deterministic job continues independently during Groq cooldown
        enqueue_investigation_job(
            self.conn, cik="0000037996", accession="0000037996-26-000086",
            period_end="2026-03-31", metric="current_debt_usd_m", fiscal_quarter=1,
        )
        r_det = run_worker_once(self.conn, worker_id="w-det", fsds_dir=str(FORD_FSDS_DIR))
        self.assertEqual(r_det["job_status"], "succeeded")
        self.assertEqual(r_det["approval_status"], "pending_human_approval")

        # 3. Another AI-dependent job sees shared cooldown and defers without calling Groq
        j_ai2 = enqueue_investigation_job(
            self.conn, cik="0000775158", accession="0000950170-23-036332",
            period_end="2023-06-30", metric="current_debt_usd_m", fiscal_quarter=2,
        )
        oshkosh_rec = {
            "cik": "0000775158", "adsh": "0000950170-23-036332", "period": "20230630",
            "lines": [{"stmt": "BS", "tag": "LongTermDebtNoncurrent", "version": "us-gaap/2023", "plabel": "Long-term debt", "report": "4", "line": "26"}],
            "facts": {"LongTermDebtNoncurrent|us-gaap/2023|0": ["597300000"]},
            "scoped_facts": {},
        }
        with patch("dagster_investigation.investigate_with_tools") as mock_groq:
            r_ai2 = run_worker_once(self.conn, worker_id="w-2", record_json=json.dumps(oshkosh_rec))
        mock_groq.assert_not_called()
        self.assertEqual(r_ai2["job_status"], "queued")
        self.assertEqual(r_ai2["attempt_count"], 0)

        # 4. Simulate cooldown expiry + worker restart -> job resumes automatically and succeeds
        with self.conn.cursor() as cur:
            cur.execute("UPDATE public.api_rate_limits SET cooldown_until = now() - interval '1 second'")
            cur.execute("UPDATE public.investigation_jobs SET next_attempt_at = now() - interval '1 second' WHERE id = %s", (j_ai["job_id"],))

        mock_ai = json.dumps({
            "accession": "0001193125-26-057025", "period_end": "2025-12-31", "metric": "current_debt_usd_m",
            "scope": "consolidated", "status": "insufficient_evidence", "proposed_value": None, "units": "USD_M",
            "evidence_ids": ["0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0"],
            "explanation": "Recovered after cooldown.",
        })
        r_resumed = run_worker_once(
            self.conn, worker_id="w-restarted",
            record_json=json.dumps(paccar_rec), mock_ai_response_json=mock_ai,
        )
        self.assertEqual(r_resumed["job_id"], j_ai["job_id"])
        self.assertEqual(r_resumed["job_status"], "succeeded")
        self.assertEqual(r_resumed["approval_status"], "partial_unverified")

    def test_recovery_ticket_import_and_company_grouped_investigations(self):
        with self.conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS public.sector_audit_queue (
                  id bigserial PRIMARY KEY,
                  cik text NOT NULL,
                  company text NOT NULL,
                  accession text NOT NULL,
                  period_end date NOT NULL,
                  field text NOT NULL,
                  filing_url text NOT NULL,
                  review text NOT NULL,
                  next_step text NOT NULL,
                  loaded_at timestamptz NOT NULL DEFAULT now()
                );
                INSERT INTO public.company_quarterly_facts (
                  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
                  accession, filing_date, filing_url, current_debt_usd_m, data_status, source_run_id
                ) VALUES (
                  '0000037996', 'FORD MOTOR CO', '3711', 'Automakers', 2026, 1, '2026-03-31',
                  '0000037996-26-000086', '2026-04-30', 'https://www.sec.gov/f', NULL, 'review', 100
                );
                INSERT INTO public.sector_audit_queue (cik, company, accession, period_end, field, filing_url, review, next_step)
                VALUES ('0000037996', 'FORD MOTOR CO', '0000037996-26-000086', '2026-03-31', 'current_debt_usd_m', 'https://www.sec.gov/f', 'current debt mapping requires review (companyfacts lacks presentation linkbase)', 'inspect');
                """
            )
        imp = import_recovery_queue_tickets(self.conn, cik="0000037996")
        self.assertEqual(imp["imported"], 1)
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM public.investigation_jobs")
            self.assertEqual(cur.fetchone()[0], 0)

        grouped = run_company_grouped_investigations(self.conn, cik="0000037996", fsds_dir=str(FORD_FSDS_DIR))
        self.assertEqual(grouped["groups"], 1)
        self.assertEqual(grouped["ai_calls_used"], 0)
        self.assertEqual(grouped["outcomes"][0]["approval_status"], "approved")
        self.assertEqual(str(grouped["outcomes"][0]["value_usd_m"]), "50791")


if __name__ == "__main__":
    unittest.main()
