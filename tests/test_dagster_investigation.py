"""Tests for the isolated Dagster investigation job (Ford skipping AI vs. PACCAR entering AI)."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

from dagster import FilesystemIOManager

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from dagster_investigation import (
    call_ai_investigation,
    investigate_exception_job,
    retrieve_trusted_evidence,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
FORD_FSDS_DIR = REPO_ROOT / "FilingSignal-Debug-8fe1ad7" / "sector-march-reconstruction"


class DagsterInvestigationTests(unittest.TestCase):
    def test_ford_2026_q1_resolves_deterministically_and_skips_ai(self):
        if not FORD_FSDS_DIR.exists():
            self.skipTest("Local FSDS fixture not available in CI")
        with tempfile.TemporaryDirectory() as tmp:
            res = investigate_exception_job.execute_in_process(
                run_config={
                    "ops": {
                        "load_exception_target": {
                            "config": {
                                "cik": "0000037996",
                                "accession": "0000037996-26-000086",
                                "period_end": "2026-03-31",
                                "metric": "current_debt_usd_m",
                                "quarter": 1,
                                "fsds_dir": str(FORD_FSDS_DIR),
                                "output_dir": tmp,
                            }
                        }
                    }
                },
                resources={"io_manager": FilesystemIOManager(base_dir=tmp)},
            )
            self.assertTrue(res.success)
            skipped = {e.node_handle.name for e in res.get_step_skipped_events()}
            self.assertIn("call_ai_investigation", skipped)
            summary = res.output_for_node("verify_and_record_outcome")
            self.assertTrue(summary["ai_skipped"])
            self.assertEqual(summary["final_decision"], "accept_deterministic")
            self.assertEqual(summary["value_usd_m"], "50791")
            self.assertTrue((Path(tmp) / "0000037996-26-000086_current_debt_usd_m.json").exists())

    def test_paccar_2025_q4_enters_ai_branch_with_mocked_response(self):
        paccar_rec = {
            "cik": "0000075362",
            "adsh": "0001193125-26-057025",
            "period": "20251231",
            "lines": [
                {"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper and bank loans", "report": "4", "line": "27"},
                {"stmt": "BS", "tag": "NotesPayable", "version": "us-gaap/2025", "plabel": "Term notes", "report": "4", "line": "28"},
            ],
            "facts": {},
            "scoped_facts": {
                "CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"],
                "NotesPayable|us-gaap/2025|0|BusinessSegments=FinancialServices;": ["10646800000"],
            },
        }
        mock_ai = {
            "accession": "0001193125-26-057025",
            "period_end": "2025-12-31",
            "metric": "current_debt_usd_m",
            "scope": "consolidated",
            "status": "insufficient_evidence",
            "proposed_value": None,
            "units": "USD_M",
            "evidence_ids": [
                "0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0",
            ],
            "explanation": "Financial Services segment totals only; no consolidated current debt.",
        }
        with tempfile.TemporaryDirectory() as tmp:
            res = investigate_exception_job.execute_in_process(
                run_config={
                    "ops": {
                        "load_exception_target": {
                            "config": {
                                "cik": "0000075362",
                                "accession": "0001193125-26-057025",
                                "period_end": "2025-12-31",
                                "metric": "current_debt_usd_m",
                                "quarter": 4,
                                "fsds_dir": "",
                                "record_json": json.dumps(paccar_rec),
                                "mock_ai_response_json": json.dumps(mock_ai),
                                "output_dir": tmp,
                            }
                        }
                    }
                },
                resources={"io_manager": FilesystemIOManager(base_dir=tmp)},
            )
            self.assertTrue(res.success)
            skipped = {e.node_handle.name for e in res.get_step_skipped_events()}
            self.assertNotIn("call_ai_investigation", skipped)
            summary = res.output_for_node("verify_and_record_outcome")
            self.assertFalse(summary["ai_skipped"])
            self.assertEqual(summary["final_decision"], "partial_resolution")
            self.assertIsNone(summary["value_usd_m"])
            self.assertIsNotNone(summary["proposal"]["partial_resolution"])
            self.assertTrue((Path(tmp) / "0001193125-26-057025_current_debt_usd_m.json").exists())

    def test_retry_policies_are_bounded_without_multiplication(self):
        self.assertEqual(retrieve_trusted_evidence.retry_policy.max_retries, 2)
        self.assertEqual(call_ai_investigation.retry_policy.max_retries, 2)


if __name__ == "__main__":
    unittest.main()
