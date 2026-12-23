"""Integration tests for PostgreSQL exception workflow & resolution overlay against isolated PGlite."""

from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from dagster import FilesystemIOManager

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
BASE_MIGRATIONS = Path(__file__).resolve().parents[1] / "sql" / "migrations.sql"
PG_BRIDGE = REPO_ROOT / "FilingSignal-Debug-8fe1ad7" / "phase4" / "pg_bridge.mjs"
FORD_FSDS_DIR = REPO_ROOT / "FilingSignal-Debug-8fe1ad7" / "sector-march-reconstruction"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from dagster_investigation import investigate_exception_job
from exception_persistence import (
    apply_migrations,
    persist_investigation_outcome,
    record_human_decision,
    submit_dispute,
    supersede_approved_resolutions,
    suspend_resolution_overlay,
)


def _to_pg_params(sql: str, params):
    if params is None:
        return sql, None
    idx = 0
    def _repl(_):
        nonlocal idx
        idx += 1
        return f"${idx}"
    return re.sub(r"%s", _repl, sql), list(params)


class _PGliteCursor:
    def __init__(self, conn):
        self._conn = conn
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql: str, params=None):
        pg_sql, pg_params = _to_pg_params(sql, params)
        self._conn._proc.stdin.write(json.dumps({"sql": pg_sql, "params": pg_params}) + "\n")
        self._conn._proc.stdin.flush()
        resp = json.loads(self._conn._proc.stdout.readline())
        if "error" in resp:
            raise RuntimeError(resp["error"])
        self._rows = resp.get("rows", [])

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class PGliteConnection:
    """Minimal DB-API wrapper over FilingSignal-Debug's local PGlite PostgreSQL bridge."""

    def __init__(self, data_dir: str):
        self._proc = subprocess.Popen(
            ["node", str(PG_BRIDGE), data_dir],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def cursor(self):
        return _PGliteCursor(self)

    def commit(self):
        pass

    def close(self):
        if self._proc.stdin and not self._proc.stdin.closed:
            self._proc.stdin.close()
        self._proc.wait(timeout=10)


class ExceptionWorkflowPostgresTests(unittest.TestCase):
    def setUp(self):
        if not PG_BRIDGE.exists():
            self.skipTest("Local PGlite bridge not available in CI")
        self._tmp = tempfile.TemporaryDirectory()
        self.db_dir = Path(self._tmp.name) / "pgdata"
        self.conn = PGliteConnection(str(self.db_dir))
        # Create base company_quarterly_facts table (mirrors production schema in isolation)
        base_sql = BASE_MIGRATIONS.read_text(encoding="utf-8")
        cqf_start = base_sql.index("CREATE TABLE IF NOT EXISTS public.company_quarterly_facts")
        cqf_end = base_sql.index("CREATE TABLE IF NOT EXISTS public.company_filing_versions")
        with self.conn.cursor() as cur:
            cur.execute(base_sql[cqf_start:cqf_end])
        apply_migrations(self.conn)

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _insert_ford_fact(self, accession="0000037996-26-000086", source_run_id=48440106927):
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.company_quarterly_facts (
                  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
                  accession, filing_date, filing_url, cash_usd_m, current_debt_usd_m,
                  cash_to_current_debt, ocf_ytd_usd_m, capex_ytd_usd_m, ocf_quarter_usd_m,
                  capex_quarter_usd_m, free_cash_flow_usd_m, data_status, source_mode, source_run_id
                ) VALUES (
                  '0000037996', 'FORD MOTOR CO', '3711', 'Motor Vehicles', 2026, 1, '2026-03-31',
                  %s, '2026-04-30', 'https://sec.gov/x', 17649, NULL, NULL, 1316, 2376, 1316, 2376, -1060,
                  'review', 'company_ingest', %s
                )
                ON CONFLICT (cik, fiscal_year, fiscal_quarter) DO UPDATE
                  SET accession = EXCLUDED.accession, source_run_id = EXCLUDED.source_run_id
                """,
                (accession, source_run_id),
            )

    def test_psycopg_installed_in_dagster_runtime(self):
        import psycopg
        self.assertTrue(hasattr(psycopg, "connect"))

    def test_effective_view_applies_approved_overlay_and_recalculates_metrics(self):
        self._insert_ford_fact(source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "deterministic_only", "ai_skipped": True,
            "final_decision": "accept_deterministic", "value_usd_m": "50791", "basis": "segment_partition_debt",
        }
        r = persist_investigation_outcome(
            self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1,
            filing_version_id=601, source_run_id=48440106927,
        )

        # Before approval: effective view does NOT apply overlay
        with self.conn.cursor() as cur:
            cur.execute("SELECT current_debt_usd_m, effective_current_debt_usd_m, debt_overlay_applied, effective_cash_to_current_debt FROM public.v_effective_company_quarterly_facts WHERE cik='0000037996'")
            orig, eff_debt, applied, eff_ratio = cur.fetchone()
            self.assertIsNone(orig)
            self.assertIsNone(eff_debt)
            self.assertFalse(applied)
            self.assertIsNone(eff_ratio)

        # Approve -> effective view applies overlay, recalculates ratio, retains provenance & status
        record_human_decision(
            self.conn, exception_id=r["exception_id"], resolution_id=r["resolution_id"],
            approved=True, reviewer="rohit.chitale", note="Note 12 verified",
        )
        with self.conn.cursor() as cur:
            cur.execute("""
                SELECT current_debt_usd_m, effective_current_debt_usd_m, debt_overlay_applied,
                       effective_cash_to_current_debt, effective_debt_basis, effective_data_status,
                       overlay_resolution_id, overlay_source_run_id
                  FROM public.v_effective_company_quarterly_facts WHERE cik='0000037996'
            """)
            orig, eff_debt, applied, eff_ratio, eff_basis, eff_status, ov_res, ov_run = cur.fetchone()
            self.assertIsNone(orig)  # original financial record preserved untouched
            self.assertEqual(Decimal(str(eff_debt)), Decimal("50791"))
            self.assertTrue(applied)
            self.assertAlmostEqual(float(eff_ratio), 17649.0 / 50791.0, places=6)
            self.assertEqual(eff_basis, "segment_partition_debt")
            self.assertEqual(eff_status, "complete")
            self.assertEqual(ov_res, r["resolution_id"])
            self.assertEqual(ov_run, 48440106927)

        # Revision mismatch guard: if source_run_id changes, old overlay no longer applies
        self._insert_ford_fact(source_run_id=99999999999)
        with self.conn.cursor() as cur:
            cur.execute("SELECT effective_current_debt_usd_m, debt_overlay_applied FROM public.v_effective_company_quarterly_facts WHERE cik='0000037996'")
            eff_debt2, applied2 = cur.fetchone()
            self.assertIsNone(eff_debt2)
            self.assertFalse(applied2)

    def test_stale_approval_and_concurrent_approval_rejected_with_rollback(self):
        self._insert_ford_fact(accession="0000037996-26-000086", source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "deterministic_only", "ai_skipped": True,
            "final_decision": "accept_deterministic", "value_usd_m": "50791", "basis": "segment_partition_debt",
        }
        r = persist_investigation_outcome(
            self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1,
            filing_version_id=601, source_run_id=48440106927,
        )

        # Simulate newer source_run_id superseding active record -> stale approval must fail & rollback
        self._insert_ford_fact(accession="0000037996-26-000086", source_run_id=55555555555)
        with self.assertRaises(RuntimeError) as stale_err:
            record_human_decision(
                self.conn, exception_id=r["exception_id"], resolution_id=r["resolution_id"],
                approved=True, reviewer="rohit.chitale",
            )
        self.assertIn("Stale proposal", str(stale_err.exception))

        # Verify rollback: status still awaiting_approval and no human_approved audit event
        with self.conn.cursor() as cur:
            cur.execute("SELECT investigation_status FROM public.exceptions WHERE id = %s", (r["exception_id"],))
            self.assertEqual(cur.fetchone()[0], "awaiting_approval")
            cur.execute("SELECT COUNT(*) FROM public.audit_history WHERE exception_id = %s AND event_type = 'human_approved'", (r["exception_id"],))
            self.assertEqual(cur.fetchone()[0], 0)

        # Restore matching source_run_id, approve once, then reject concurrent second approval
        self._insert_ford_fact(accession="0000037996-26-000086", source_run_id=48440106927)
        record_human_decision(
            self.conn, exception_id=r["exception_id"], resolution_id=r["resolution_id"],
            approved=True, reviewer="rohit.chitale",
        )
        with self.assertRaises(RuntimeError) as conc_err:
            record_human_decision(
                self.conn, exception_id=r["exception_id"], resolution_id=r["resolution_id"],
                approved=True, reviewer="second.analyst",
            )
        self.assertIn("not pending approval", str(conc_err.exception))

    def test_transaction_rollback_when_audit_insert_fails(self):
        self._insert_ford_fact(source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "deterministic_only", "ai_skipped": True,
            "final_decision": "accept_deterministic", "value_usd_m": "50791", "basis": "segment_partition_debt",
        }
        r = persist_investigation_outcome(
            self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1, source_run_id=48440106927,
        )
        # Force audit_history insert to fail via a temporary trigger -> UPDATEs must roll back
        with self.conn.cursor() as cur:
            cur.execute("""
                CREATE OR REPLACE FUNCTION public.fail_audit_test() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'forced audit failure'; END; $$;
                CREATE TRIGGER trg_fail_audit_test BEFORE INSERT ON public.audit_history
                FOR EACH ROW EXECUTE FUNCTION public.fail_audit_test();
            """)
        with self.assertRaises(RuntimeError) as err:
            record_human_decision(
                self.conn, exception_id=r["exception_id"], resolution_id=r["resolution_id"],
                approved=True, reviewer="rohit.chitale",
            )
        self.assertIn("forced audit failure", str(err.exception))
        with self.conn.cursor() as cur:
            cur.execute("SELECT approval_status FROM public.resolutions WHERE id = %s", (r["resolution_id"],))
            self.assertEqual(cur.fetchone()[0], "pending_human_approval")
            cur.execute("SELECT investigation_status FROM public.exceptions WHERE id = %s", (r["exception_id"],))
            self.assertEqual(cur.fetchone()[0], "awaiting_approval")

    def test_audit_history_is_immutable(self):
        self._insert_ford_fact(source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "deterministic_only", "ai_skipped": True,
            "final_decision": "accept_deterministic", "value_usd_m": "50791", "basis": "segment_partition_debt",
        }
        r = persist_investigation_outcome(self.conn, summary, cik="0000037996", filing_version_id=601, source_run_id=48440106927)
        with self.assertRaises(RuntimeError):
            with self.conn.cursor() as cur:
                cur.execute("UPDATE public.audit_history SET event_type = 'tampered' WHERE id = %s", (r["audit_id"],))
        with self.assertRaises(RuntimeError):
            with self.conn.cursor() as cur:
                cur.execute("DELETE FROM public.audit_history WHERE id = %s", (r["audit_id"],))

    def test_missing_source_run_id_cannot_bypass_stale_check_and_supersede_preserves_audit(self):
        self._insert_ford_fact(source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "deterministic_only", "ai_skipped": True,
            "final_decision": "accept_deterministic", "value_usd_m": "50791", "basis": "segment_partition_debt",
        }
        # Missing source_run_id must be rejected on approval
        r_unver = persist_investigation_outcome(self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1)
        with self.assertRaises(RuntimeError) as err:
            record_human_decision(
                self.conn, exception_id=r_unver["exception_id"], resolution_id=r_unver["resolution_id"],
                approved=True, reviewer="rohit.chitale",
            )
        self.assertIn("lacks source_run_id", str(err.exception))

        # Approve with exact source_run_id, then supersede when newer revision arrives
        r_ver = persist_investigation_outcome(
            self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1, source_run_id=48440106927,
        )
        record_human_decision(
            self.conn, exception_id=r_ver["exception_id"], resolution_id=r_ver["resolution_id"],
            approved=True, reviewer="rohit.chitale",
        )
        sup = supersede_approved_resolutions(
            self.conn, cik="0000037996", period_end="2026-03-31",
            new_accession="0000037996-26-000086-A", new_source_run_id=55555555555,
        )
        self.assertEqual(len(sup), 1)
        with self.conn.cursor() as cur:
            cur.execute("SELECT approval_status FROM public.resolutions WHERE id = %s", (r_ver["resolution_id"],))
            self.assertEqual(cur.fetchone()[0], "superseded")
            cur.execute("SELECT event_type FROM public.audit_history WHERE exception_id = %s ORDER BY id", (r_ver["exception_id"],))
            events = [row[0] for row in cur.fetchall()]
            self.assertIn("human_approved", events)
            self.assertIn("resolution_superseded", events)

    def test_quarterly_capex_consecutive_and_basis_and_zero_denominator_guards(self):
        with self.conn.cursor() as cur:
            # Q1 with capex_ppe=100, cash=1000, current_debt=0 (zero denominator -> ratio NULL)
            cur.execute("""
                INSERT INTO public.company_quarterly_facts (
                  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
                  accession, filing_date, filing_url, cash_usd_m, current_debt_usd_m,
                  ocf_ytd_usd_m, capex_ytd_usd_m, ocf_quarter_usd_m, capex_quarter_usd_m,
                  capex_basis, data_status, source_mode, source_run_id
                ) VALUES
                ('0001534701', 'PHILLIPS 66', '2911', 'Petroleum', 2025, 1, '2025-03-31',
                 'acc-q1', '2025-05-01', 'u1', 1000, 0, 500, 100, 500, 100, 'capex_ppe', 'complete', 'sector_fsds', 101),
                ('0001534701', 'PHILLIPS 66', '2911', 'Petroleum', 2025, 2, '2025-06-30',
                 'acc-q2', '2025-08-01', 'u2', 1000, 500, 1200, NULL, 700, NULL, '', 'review', 'sector_fsds', 102),
                ('0001534701', 'PHILLIPS 66', '2911', 'Petroleum', 2025, 4, '2025-12-31',
                 'acc-q4', '2026-02-20', 'u4', 1000, 500, 3000, NULL, 900, NULL, '', 'review', 'sector_fsds', 104)
            """)
        # Approve Q2 CapEx YTD=260 with compatible basis 'capex_ppe' -> Q2 quarter = 260 - 100 = 160, FCF = 700 - 160 = 540
        r_q2 = persist_investigation_outcome(
            self.conn,
            {"accession": "acc-q2", "period_end": "2025-06-30", "metric": "capex_ytd_usd_m",
             "resolution_path": "deterministic_only", "ai_skipped": True,
             "final_decision": "accept_deterministic", "value_usd_m": "260", "basis": "capex_ppe"},
            cik="0001534701", fiscal_year=2025, fiscal_quarter=2, source_run_id=102,
        )
        record_human_decision(self.conn, exception_id=r_q2["exception_id"], resolution_id=r_q2["resolution_id"], approved=True, reviewer="r")

        # Approve Q4 CapEx YTD=600 with 'capex_ppe' -> Q3 is missing (non-consecutive!) so Q4 quarter & FCF must be NULL
        r_q4 = persist_investigation_outcome(
            self.conn,
            {"accession": "acc-q4", "period_end": "2025-12-31", "metric": "capex_ytd_usd_m",
             "resolution_path": "deterministic_only", "ai_skipped": True,
             "final_decision": "accept_deterministic", "value_usd_m": "600", "basis": "capex_ppe"},
            cik="0001534701", fiscal_year=2025, fiscal_quarter=4, source_run_id=104,
        )
        record_human_decision(self.conn, exception_id=r_q4["exception_id"], resolution_id=r_q4["resolution_id"], approved=True, reviewer="r")

        with self.conn.cursor() as cur:
            cur.execute("""
                SELECT fiscal_quarter, effective_cash_to_current_debt, effective_capex_quarter_usd_m,
                       effective_free_cash_flow_usd_m, effective_data_status
                  FROM public.v_effective_company_quarterly_facts
                 WHERE cik = '0001534701' ORDER BY fiscal_quarter
            """)
            q1, q2, q4 = cur.fetchall()
            self.assertIsNone(q1[1])  # zero denominator guard
            self.assertEqual(Decimal(str(q2[2])), Decimal("160"))
            self.assertEqual(Decimal(str(q2[3])), Decimal("540"))
            self.assertEqual(q2[4], "complete")
            self.assertIsNone(q4[2])  # non-consecutive Q4 after Q2 -> NULL
            self.assertIsNone(q4[3])
            self.assertEqual(q4[4], "review")

    def test_dagster_persists_ford_and_paccar_to_isolated_postgres(self):
        paccar_rec = {
            "cik": "0000075362", "adsh": "0001193125-26-057025", "period": "20251231",
            "lines": [
                {"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper and bank loans", "report": "4", "line": "27"},
            ],
            "facts": {},
            "scoped_facts": {
                "CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"],
            },
        }
        mock_ai = {
            "accession": "0001193125-26-057025", "period_end": "2025-12-31", "metric": "current_debt_usd_m",
            "scope": "consolidated", "status": "insufficient_evidence", "proposed_value": None, "units": "USD_M",
            "evidence_ids": ["0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0"],
            "explanation": "Financial Services segment only.",
        }

        class _ConnCtx:
            def __init__(self, conn): self._c = conn
            def __enter__(self): return self._c
            def __exit__(self, *a): return False

        with patch("dagster_investigation._connect_db", return_value=_ConnCtx(self.conn)):
            ford_res = investigate_exception_job.execute_in_process(
                run_config={"ops": {"load_exception_target": {"config": {
                    "cik": "0000037996", "accession": "0000037996-26-000086", "period_end": "2026-03-31",
                    "metric": "current_debt_usd_m", "quarter": 1, "fsds_dir": str(FORD_FSDS_DIR),
                    "persistence_dsn": "pglite://isolated", "filing_version_id": 601, "source_run_id": 48440106927,
                    "output_dir": str(Path(self._tmp.name) / "out"),
                }}}},
                resources={"io_manager": FilesystemIOManager(base_dir=self._tmp.name)},
            )
            self.assertTrue(ford_res.success)
            self.assertEqual(ford_res.output_for_node("verify_and_record_outcome")["persistence"]["approval_status"], "pending_human_approval")

            paccar_res = investigate_exception_job.execute_in_process(
                run_config={"ops": {"load_exception_target": {"config": {
                    "cik": "0000075362", "accession": "0001193125-26-057025", "period_end": "2025-12-31",
                    "metric": "current_debt_usd_m", "quarter": 4, "fsds_dir": "",
                    "record_json": json.dumps(paccar_rec), "mock_ai_response_json": json.dumps(mock_ai),
                    "persistence_dsn": "pglite://isolated", "filing_version_id": 296, "source_run_id": 47926007422,
                    "output_dir": str(Path(self._tmp.name) / "out"),
                }}}},
                resources={"io_manager": FilesystemIOManager(base_dir=self._tmp.name)},
            )
            self.assertTrue(paccar_res.success)
            self.assertEqual(paccar_res.output_for_node("verify_and_record_outcome")["persistence"]["approval_status"], "partial_unverified")

    def test_disclosure_facts_atomic_persistence_dedup_rollback_and_migration_compat(self):
        # 1. Re-running apply_migrations is idempotent (migration compatibility)
        apply_migrations(self.conn)

        summary = {
            "accession": "0001534504-26-000010", "period_end": "2025-12-31", "metric": "current_debt_usd_m",
            "resolution_path": "ai_live", "ai_skipped": False, "final_decision": "abstain",
            "proposal": {"status": "insufficient_evidence", "evidence_ids": [], "explanation": "Ambiguous."},
            "verification": {"decision": "abstain", "reason": "abstained"},
        }
        df_payload = {
            "df_zero": {
                "cik": "0001534504", "accession": "0001534504-26-000010",
                "extraction_method": "xbrl_tagged", "concept": "DebtCurrent",
                "table_headers": ["Dec. 31, 2025"], "row_label": "Unamortized Discount",
                "period": "Dec. 31, 2025", "unit": "USD", "scale": 1000000,
                "dimensions": "", "measurement_basis": "carrying value",
                "value": "0", "is_explicit_zero": True, "is_missing": False,
                "ambiguous_header": False, "conflict": False, "candidate_values": [], "conflict_sources": [],
                "source_ref": "sec_edgar#0001534504-26-000010:R42.htm:R4:C2",
            },
            "df_missing": {
                "cik": "0001534504", "accession": "0001534504-26-000010",
                "extraction_method": "html_table", "concept": "",
                "table_headers": ["2025"], "row_label": "Term Loan",
                "period": "2025", "unit": "USD", "scale": 1000000,
                "dimensions": "", "measurement_basis": "",
                "value": None, "is_explicit_zero": False, "is_missing": True,
                "ambiguous_header": True, "conflict": False, "candidate_values": [], "conflict_sources": [],
                "source_ref": "sec_edgar#0001534504-26-000010:R42.htm:R5:C2",
            },
            "df_conflict": {
                "cik": "0001534504", "accession": "0001534504-26-000010",
                "extraction_method": "html_table", "concept": "",
                "table_headers": ["2025"], "row_label": "Revolving Credit Facility",
                "period": "2025", "unit": "USD", "scale": 1000000,
                "dimensions": "", "measurement_basis": "",
                "value": None, "is_explicit_zero": False, "is_missing": False,
                "ambiguous_header": True, "conflict": True,
                "candidate_values": ["125000000", "140000000"],
                "conflict_sources": [
                    {"value": "125000000", "unit": "USD", "source_ref": "sec_edgar#0001534504-26-000010:R42.htm:R3:C2"},
                    {"value": "140000000", "unit": "USD", "source_ref": "sec_edgar#0001534504-26-000010:R42.htm:R4:C2"},
                ],
                "source_ref": "sec_edgar#0001534504-26-000010:R42.htm:R3:C2; sec_edgar#0001534504-26-000010:R42.htm:R4:C2",
            },
        }
        r1 = persist_investigation_outcome(self.conn, summary, disclosure_facts=df_payload, cik="0001534504", fiscal_year=2025, fiscal_quarter=4)
        # 2. Deduplication: persisting again does not duplicate evidence or disclosure_facts
        r2 = persist_investigation_outcome(self.conn, summary, disclosure_facts=df_payload, cik="0001534504", fiscal_year=2025, fiscal_quarter=4)
        self.assertEqual(r1["exception_id"], r2["exception_id"])

        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM public.evidence WHERE exception_id = %s", (r1["exception_id"],))
            self.assertEqual(cur.fetchone()[0], 3)
            cur.execute(
                """
                SELECT e.evidence_id, e.value, df.is_explicit_zero, df.is_missing, df.ambiguous_header, df.conflict_sources
                  FROM public.evidence e
                  JOIN public.disclosure_facts df ON df.evidence_id = e.id
                 WHERE e.exception_id = %s
                 ORDER BY e.evidence_id
                """,
                (r1["exception_id"],),
            )
            rows = {row[0]: row for row in cur.fetchall()}
            self.assertEqual(float(rows["df_zero"][1]), 0.0)
            self.assertTrue(rows["df_zero"][2])
            self.assertFalse(rows["df_zero"][3])
            self.assertIsNone(rows["df_missing"][1])
            self.assertFalse(rows["df_missing"][2])
            self.assertTrue(rows["df_missing"][3])
            self.assertTrue(rows["df_missing"][4])
            self.assertEqual(len(rows["df_conflict"][5]), 2)

        # 3. Atomic rollback: invalid extraction_method fails CHECK constraint -> rolls back evidence too
        bad_df = {
            "df_ok": {**df_payload["df_zero"], "accession": "0001534504-26-999999"},
            "df_bad": {**df_payload["df_zero"], "accession": "0001534504-26-999999", "extraction_method": "invalid_method"},
        }
        bad_summary = {**summary, "accession": "0001534504-26-999999"}
        with self.assertRaises(RuntimeError):
            persist_investigation_outcome(self.conn, bad_summary, disclosure_facts=bad_df, cik="0001534504", fiscal_year=2025, fiscal_quarter=4)
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM public.exceptions WHERE accession = '0001534504-26-999999'")
            self.assertEqual(cur.fetchone()[0], 0)
            cur.execute("SELECT COUNT(*) FROM public.evidence WHERE accession = '0001534504-26-999999'")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_partial_resolution_persists_trace_and_is_excluded_from_official_metrics(self):
        self._insert_ford_fact(source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "ai_live", "ai_skipped": False,
            "final_decision": "partial_resolution",
            "proposal": {
                "status": "partial_resolution",
                "proposed_value": None,
                "rule_id": "CD-MATURITY-003",
                "rule_version": "1.0.0",
                "evidence_ids": ["ev1"],
                "partial_resolution": {
                    "alternative_value_usd_m": "50000",
                    "measurement_basis": "principal_only",
                    "calculation": "50000 USD_M",
                    "assumptions": ["Unreconciled discount"],
                    "source_refs": ["sec_edgar#R10.htm"],
                    "uncertainty": "Missing unamortized discount",
                },
                "explanation": "Partial estimate only.",
            },
            "verification": {
                "decision": "partial_resolution",
                "reconciliation_basis": "principal_only",
                "rule_id": "CD-MATURITY-003",
                "rule_version": "1.0.0",
                "calculation_trace": {"rule_id": "CD-MATURITY-003", "excluded_from_official_metrics": True},
                "reason": "partial resolution",
            },
        }
        r = persist_investigation_outcome(
            self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1, source_run_id=48440106927,
        )
        self.assertEqual(r["investigation_status"], "partial_resolution")
        self.assertEqual(r["approval_status"], "partial_unverified")

        with self.conn.cursor() as cur:
            cur.execute("SELECT rule_id, rule_version, verified_value_usd_m, partial_resolution FROM public.resolutions WHERE id = %s", (r["resolution_id"],))
            rid, rver, vval, pres = cur.fetchone()
            self.assertEqual(rid, "CD-MATURITY-003")
            self.assertEqual(rver, "1.0.0")
            self.assertIsNone(vval)
            self.assertEqual(pres["alternative_value_usd_m"], "50000")

            # Excluded from official effective view (remains at original 'review' status with NULL effective debt)
            cur.execute("SELECT effective_current_debt_usd_m, effective_data_status FROM public.v_effective_company_quarterly_facts WHERE cik = '0000037996' AND fiscal_year = 2026 AND fiscal_quarter = 1")
            eff_debt, eff_status = cur.fetchone()
            self.assertIsNone(eff_debt)
            self.assertEqual(eff_status, "review")

        # Cannot be approved into official metrics
        with self.assertRaises(RuntimeError):
            record_human_decision(
                self.conn, exception_id=r["exception_id"], resolution_id=r["resolution_id"],
                approved=True, reviewer="rohit.chitale",
            )

    def test_auto_publish_dispute_thread_reinvestigation_and_overlay_suspension(self):
        self._insert_ford_fact(source_run_id=48440106927)
        summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "deterministic_only", "ai_skipped": True,
            "final_decision": "accept_deterministic", "value_usd_m": "50791", "basis": "segment_partition_debt",
            "verification": {
                "decision": "accept_deterministic", "reconciliation_basis": "segment_partition_debt",
                "rule_id": "CD-SUM-002", "rule_version": "1.0.0",
                "calculation_trace": {
                    "rule_id": "CD-SUM-002", "rule_version": "1.0.0",
                    "measurement_basis": "segment_partition_debt",
                    "calculation_breakdown": "3268 + 47523 = 50791 USD_M",
                    "inputs": [{"concept": "DebtCurrent", "relevance": "Consolidated segment partition"}],
                    "limitations": ["USD-only consolidated XBRL facts."],
                },
            },
        }
        # Fresh & verified -> auto-published immediately
        pub = persist_investigation_outcome(
            self.conn, summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1, source_run_id=48440106927, auto_publish=True,
        )
        self.assertEqual(pub["approval_status"], "approved")
        self.assertEqual(pub["investigation_status"], "approved")

        with self.conn.cursor() as cur:
            cur.execute("SELECT effective_current_debt_usd_m FROM public.v_effective_company_quarterly_facts WHERE cik = '0000037996' AND fiscal_year = 2026 AND fiscal_quarter = 1")
            self.assertEqual(float(cur.fetchone()[0]), 50791.0)

        # Authenticated user submits dispute + discussion reply -> queues reinvestigation, never mutates financial data
        disp = submit_dispute(
            self.conn,
            exception_id=pub["exception_id"],
            resolution_id=pub["resolution_id"],
            author_email="analyst@example.com",
            reason="Check Q1 footnote for unamortized debt issuance costs.",
            supporting_evidence_refs=["sec_edgar#0000037996-26-000086:R12.htm"],
        )
        self.assertEqual(disp["status"], "open")
        self.assertIsNotNone(disp["reinvestigation_job"])
        reply = submit_dispute(
            self.conn,
            exception_id=pub["exception_id"],
            resolution_id=pub["resolution_id"],
            parent_id=disp["dispute_id"],
            author_email="reviewer@example.com",
            reason="Queued independent verification.",
        )
        self.assertEqual(reply["status"], "comment")

        # Missing evidence / abstain does NOT suspend an existing approved overlay
        abstain_summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "ai_live", "ai_skipped": False, "final_decision": "abstain",
            "proposal": {"status": "insufficient_evidence", "evidence_ids": [], "explanation": "Temporary missing evidence."},
            "verification": {"decision": "abstain", "reason": "missing evidence"},
        }
        persist_investigation_outcome(
            self.conn, abstain_summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1, source_run_id=48440106927,
        )
        with self.conn.cursor() as cur:
            cur.execute("SELECT approval_status FROM public.resolutions WHERE id = %s", (pub["resolution_id"],))
            self.assertEqual(cur.fetchone()[0], "approved")

        # Independent verification invalidation (reject) DOES suspend the overlay, reverting official metric to original NULL
        inv_summary = {
            "accession": "0000037996-26-000086", "period_end": "2026-03-31", "metric": "current_debt_usd_m",
            "resolution_path": "ai_live", "ai_skipped": False, "final_decision": "reject",
            "proposal": {"status": "resolved_candidate", "proposed_value": "50791", "evidence_ids": ["ev1"], "explanation": "Invalidated on independent check."},
            "verification": {"decision": "reject", "reason": "invalidated on independent verification"},
        }
        persist_investigation_outcome(
            self.conn, inv_summary, cik="0000037996", fiscal_year=2026, fiscal_quarter=1, source_run_id=48440106927,
        )
        with self.conn.cursor() as cur:
            cur.execute("SELECT approval_status, calculation_trace FROM public.resolutions WHERE id = %s", (pub["resolution_id"],))
            old_status, old_trace = cur.fetchone()
            self.assertEqual(old_status, "suspended")
            self.assertEqual(old_trace["rule_id"], "CD-SUM-002")
            cur.execute("SELECT effective_current_debt_usd_m FROM public.v_effective_company_quarterly_facts WHERE cik = '0000037996' AND fiscal_year = 2026 AND fiscal_quarter = 1")
            self.assertIsNone(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM public.exception_disputes WHERE exception_id = %s", (pub["exception_id"],))
            self.assertEqual(cur.fetchone()[0], 2)

    def test_genuine_four_company_investigations_and_incremental_recovery_rate(self):
        import sector_financials as sf

        raw_2026_q1 = REPO_ROOT / "Raw_SEC" / "2026q1"
        if not raw_2026_q1.exists():
            self.skipTest("Raw_SEC/2026q1 not available")
        recs = {
            r["adsh"]: r
            for r in sf.read_quarter(raw_2026_q1, {"sic_codes": {"3711", "2911"}, "start_year": 2025, "end_year": 2025})
            if r["adsh"] in {"0001193125-26-057025", "0001534504-26-000010", "0001534701-26-000006"}
        }
        cases = [
            ("0000037996", "0000037996-26-000086", "2026-03-31", 1, str(FORD_FSDS_DIR), ""),
            ("0001193125-26-057025", "0001193125-26-057025", "2025-12-31", 4, "", json.dumps(recs["0001193125-26-057025"])),
            ("0001534504-26-000010", "0001534504-26-000010", "2025-12-31", 4, "", json.dumps(recs["0001534504-26-000010"])),
            ("0001534701-26-000006", "0001534701-26-000006", "2025-12-31", 4, "", json.dumps(recs["0001534701-26-000006"])),
        ]
        # Fix cik for non-Ford cases
        ciks = ["0000037996", "0000075362", "0001534504", "0001534701"]
        recovered = 0
        for cik, (_, adsh, pend, qtr, fdir, rjson) in zip(ciks, cases):
            cfg = {"ops": {"load_exception_target": {"config": {
                "cik": cik, "accession": adsh, "period_end": pend,
                "metric": "current_debt_usd_m", "quarter": qtr,
                "fsds_dir": fdir, "record_json": rjson,
                "mock_ai_response_json": json.dumps({
                    "accession": adsh, "period_end": pend, "metric": "current_debt_usd_m",
                    "scope": "consolidated", "status": "insufficient_evidence", "proposed_value": None,
                    "units": "USD_M", "evidence_ids": [], "explanation": "No consolidated DebtCurrent.",
                }) if not fdir else "",
                "output_dir": str(Path(self._tmp.name) / "out4"),
            }}}}
            res = investigate_exception_job.execute_in_process(
                run_config=cfg,
                resources={"io_manager": FilesystemIOManager(base_dir=self._tmp.name)},
            )
            self.assertTrue(res.success)
            summary = res.output_for_node("verify_and_record_outcome")
            if summary["final_decision"] in ("accept_deterministic", "accept_for_human_review"):
                recovered += 1
        recovery_rate = recovered / len(cases)
        # Ford (50791) and Phillips 66 (1038) resolve deterministically (2/4 = 50%); PACCAR & PBF abstain
        self.assertGreaterEqual(recovery_rate, 0.5)

    def test_unambiguous_revision_check_dependent_ratios_capex_fcf_exclusion_and_rollback(self):
        with self.conn.cursor() as cur:
            # Insert Q1 (with missing debt & missing CapEx) and Q2 (with YTD CapEx=35, OCF_Q=25, cash=100, debt=50)
            cur.execute(
                """
                INSERT INTO public.company_quarterly_facts (
                  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
                  accession, filing_date, filing_url, cash_usd_m, current_debt_usd_m,
                  cash_to_current_debt, ocf_ytd_usd_m, capex_ytd_usd_m, ocf_quarter_usd_m, capex_quarter_usd_m,
                  free_cash_flow_usd_m, cash_basis, debt_basis, ocf_basis, capex_basis,
                  data_status, source_mode, source_run_id
                ) VALUES
                ('0000999001', 'RATIO CORP', '2834', 'Pharma', 2025, 1, '2025-03-31',
                 '0000999001-25-000001', '2025-05-01', 'https://www.sec.gov/q1',
                 100, NULL, NULL, 20, NULL, 20, NULL, NULL,
                 'cash_and_equivalents', '', 'ocf_total', '', 'review', 'sector_fsds', 10),
                ('0000999001', 'RATIO CORP', '2834', 'Pharma', 2025, 2, '2025-06-30',
                 '0000999001-25-000002', '2025-08-01', 'https://www.sec.gov/q2',
                 100, 50, 2.0, 45, 35, 25, NULL, NULL,
                 'cash_and_equivalents', 'consolidated_current_debt', 'ocf_total', 'capex_ppe', 'review', 'sector_fsds', 10)
                """
            )
            # Duplicate period_end on a newer fiscal_quarter to prove get_active_filing_revision is unambiguous
            cur.execute(
                """
                INSERT INTO public.company_quarterly_facts (
                  cik, company, sic, industry, fiscal_year, fiscal_quarter, period_end,
                  accession, filing_date, filing_url, cash_usd_m, current_debt_usd_m,
                  data_status, source_mode, source_run_id
                ) VALUES
                ('0000999001', 'RATIO CORP', '2834', 'Pharma', 2025, 3, '2025-03-31',
                 '0000999001-25-000003', '2025-09-01', 'https://www.sec.gov/q3',
                 100, 40, 'complete', 'sector_fsds', 11)
                """
            )
            cur.execute(
                "SELECT accession, source_run_id FROM public.get_active_filing_revision('0000999001', '2025-03-31')"
            )
            self.assertEqual(tuple(cur.fetchone()), ("0000999001-25-000003", 11))
            # Remove synthetic Q3 row so Q1/Q2 test continues with clean Q1 revision
            cur.execute("DELETE FROM public.company_quarterly_facts WHERE cik = '0000999001' AND fiscal_quarter = 3")

        # 1. Partial resolution must NEVER enter v_effective_company_quarterly_facts
        partial_summary = {
            "accession": "0000999001-25-000001", "period_end": "2025-03-31",
            "metric": "current_debt_usd_m", "final_decision": "partial_resolution",
            "value_usd_m": None, "basis": "segment_only", "resolution_path": "deterministic",
            "proposal": {"status": "partial_resolution", "proposed_value": 99.0, "evidence_ids": ["e_part"]},
            "verification": {"reconciliation_basis": "segment_only"},
        }
        persist_investigation_outcome(
            self.conn, partial_summary,
            evidence_items={"e_part": {"cik": "0000999001", "accession": "0000999001-25-000001", "period_end": "2025-03-31", "concept": "DebtCurrent", "taxonomy_version": "us-gaap/2025", "value": 99000000}},
            cik="0000999001", fiscal_year=2025, fiscal_quarter=1, source_run_id=10,
        )

        # 2. Approve Q1 debt (25M -> cash_to_current_debt = 100/25 = 4.0) and Q1 CapEx (15M via ppe_machinery_equipment_conditional)
        debt_res = persist_investigation_outcome(
            self.conn,
            {
                "accession": "0000999001-25-000001", "period_end": "2025-03-31",
                "metric": "current_debt_usd_m", "final_decision": "accept_deterministic",
                "value_usd_m": 25, "basis": "consolidated_current_debt", "resolution_path": "deterministic",
                "proposal": {"status": "deterministic_resolved", "proposed_value": 25, "evidence_ids": ["e_d1"]},
                "verification": {"reconciliation_basis": "consolidated_current_debt"},
            },
            evidence_items={"e_d1": {"cik": "0000999001", "accession": "0000999001-25-000001", "period_end": "2025-03-31", "concept": "DebtCurrent", "taxonomy_version": "us-gaap/2025", "value": 25000000}},
            cik="0000999001", fiscal_year=2025, fiscal_quarter=1, source_run_id=10,
            auto_publish=True,
        )
        self.assertEqual(debt_res["approval_status"], "approved")

        capex_res = persist_investigation_outcome(
            self.conn,
            {
                "accession": "0000999001-25-000001", "period_end": "2025-03-31",
                "metric": "capex_ytd_usd_m", "final_decision": "accept_deterministic",
                "value_usd_m": 15, "basis": "ppe_machinery_equipment_conditional", "resolution_path": "deterministic",
                "proposal": {"status": "deterministic_resolved", "proposed_value": 15, "evidence_ids": ["e_c1"]},
                "verification": {"reconciliation_basis": "ppe_machinery_equipment_conditional"},
            },
            evidence_items={"e_c1": {"cik": "0000999001", "accession": "0000999001-25-000001", "period_end": "2025-03-31", "concept": "PaymentsToAcquireMachineryAndEquipment", "taxonomy_version": "us-gaap/2025", "value": 15000000}},
            cik="0000999001", fiscal_year=2025, fiscal_quarter=1, source_run_id=10,
            auto_publish=True,
        )
        self.assertEqual(capex_res["approval_status"], "approved")

        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT fiscal_quarter, current_debt_usd_m, effective_current_debt_usd_m,
                       effective_cash_to_current_debt, effective_capex_quarter_usd_m,
                       effective_free_cash_flow_usd_m, effective_data_status
                  FROM public.v_effective_company_quarterly_facts
                 WHERE cik = '0000999001'
                 ORDER BY fiscal_quarter
                """
            )
            q1, q2 = cur.fetchall()
            # Q1: debt=25, cash/debt=4.0, capex_q=15, fcf=20-15=5, complete; raw debt preserved as None
            self.assertIsNone(q1[1])
            self.assertEqual(Decimal(str(q1[2])), Decimal("25"))
            self.assertEqual(Decimal(str(q1[3])), Decimal("4"))
            self.assertEqual(Decimal(str(q1[4])), Decimal("15"))
            self.assertEqual(Decimal(str(q1[5])), Decimal("5"))
            self.assertEqual(q1[6], "complete")
            # Q2: inherits Q1 effective YTD CapEx (15) -> Q2 CapEx = 35-15 = 20, FCF = 25-20 = 5, complete
            self.assertEqual(Decimal(str(q2[4])), Decimal("20"))
            self.assertEqual(Decimal(str(q2[5])), Decimal("5"))
            self.assertEqual(q2[6], "complete")

            # 3. Stale source_run_id excludes overlay automatically
            cur.execute(
                "UPDATE public.company_quarterly_facts SET source_run_id = 12 WHERE cik = '0000999001' AND fiscal_quarter = 1"
            )
            cur.execute(
                "SELECT effective_current_debt_usd_m, debt_overlay_applied FROM public.v_effective_company_quarterly_facts WHERE cik = '0000999001' AND fiscal_quarter = 1"
            )
            stale_debt, stale_flag = cur.fetchone()
            self.assertIsNone(stale_debt)
            self.assertFalse(stale_flag)

            # Restore run_id=10, then suspend debt overlay and verify it disappears
            cur.execute(
                "UPDATE public.company_quarterly_facts SET source_run_id = 10 WHERE cik = '0000999001' AND fiscal_quarter = 1"
            )
        suspend_resolution_overlay(self.conn, exception_id=debt_res["exception_id"], actor="verifier", reason="invalidated")
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT effective_current_debt_usd_m, debt_overlay_applied FROM public.v_effective_company_quarterly_facts WHERE cik = '0000999001' AND fiscal_quarter = 1"
            )
            susp_debt, susp_flag = cur.fetchone()
            self.assertIsNone(susp_debt)
            self.assertFalse(susp_flag)

            # 4. Rollback script cleanly removes all 8 workflow tables while preserving company_quarterly_facts
            rollback_sql = (Path(__file__).resolve().parents[1] / "sql" / "staging_rollback_exception_workflow.sql").read_text(encoding="utf-8")
            cur.execute(rollback_sql)
            cur.execute("SELECT COUNT(*) FROM public.company_quarterly_facts WHERE cik = '0000999001'")
            self.assertEqual(cur.fetchone()[0], 2)
            cur.execute("SELECT to_regclass('public.exceptions'), to_regclass('public.v_effective_company_quarterly_facts')")
            self.assertEqual(tuple(cur.fetchone()), (None, None))


if __name__ == "__main__":
    unittest.main()
