"""Unit and regression tests for the S&P 500 financial monitoring extension."""

from datetime import date
from pathlib import Path
import sys
import tempfile
import time
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ingest_company as ic
from sec_client import RateLimiter
from sp500_ingest import apply_sector_profile_rules, discover_predecessor_ciks, extract_raw_xbrl_facts, is_verified_predecessor
from sp500_registry import classify_sector_profile, fetch_sp500_constituents


class Sp500PipelineTests(unittest.TestCase):
    def test_rate_limiter_enforces_below_10_rps(self):
        with self.assertRaises(ValueError):
            RateLimiter(10.0)
        lim = RateLimiter(8.0)
        t0 = time.monotonic()
        for _ in range(4):
            lim.acquire()
        elapsed = time.monotonic() - t0
        self.assertGreaterEqual(elapsed, 0.30)

    def test_sector_profile_classification(self):
        self.assertEqual(classify_sector_profile("Financials", "Diversified Banks", "6021"), "bank")
        self.assertEqual(classify_sector_profile("Financials", "Property & Casualty Insurance", "6331"), "insurer")
        self.assertEqual(classify_sector_profile("Real Estate", "Industrial REITs", "6798"), "reit")
        self.assertEqual(classify_sector_profile("Information Technology", "Semiconductors", "3674"), "industrial")

    def test_bank_and_insurer_exempt_from_industrial_debt_capex_exceptions(self):
        rows = [
            {
                "accession": "0000019617-25-000001",
                "cash_usd_m": 1000.0,
                "ocf_ytd_usd_m": 500.0,
                "current_debt_usd_m": None,
                "capex_ytd_usd_m": None,
                "debt_basis": "",
                "capex_basis": "",
                "data_status": "review",
                "review": "missing debt and capex",
            }
        ]
        audit_items = [
            {"accession": "0000019617-25-000001", "field": "current_debt_usd_m"},
            {"accession": "0000019617-25-000001", "field": "capex_ytd_usd_m"},
        ]
        out_rows, out_audit = apply_sector_profile_rules(rows, audit_items, "bank")
        self.assertEqual(out_audit, [])
        self.assertEqual(out_rows[0]["debt_basis"], "not_applicable_financial_sector")
        self.assertEqual(out_rows[0]["capex_basis"], "not_applicable_financial_sector")
        self.assertEqual(out_rows[0]["data_status"], "complete")

    def test_multi_class_share_deduplication_by_cik(self):
        csv_content = (
            "Symbol,Security,GICS Sector,GICS Sub-Industry,CIK\n"
            "GOOGL,Alphabet Inc. (Class A),Communication Services,Interactive Media & Services,0001652044\n"
            "GOOG,Alphabet Inc. (Class C),Communication Services,Interactive Media & Services,0001652044\n"
            "AAPL,Apple Inc.,Information Technology,Technology Hardware,0000320193\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sp500.csv"
            p.write_text(csv_content, encoding="utf-8")
            # Uses cached SEC ticker map or CIK column directly
            recs, unmatched = fetch_sp500_constituents(
                user_agent="Test/1.0 (test@example.com)",
                csv_path=p,
                cache_dir=Path(tmp) / "cache",
                snapshot_date=date(2026, 12, 24),
            )
            ciks = [r["cik"] for r in recs]
            self.assertEqual(len(ciks), 2)
            googl = next(r for r in recs if r["cik"] == "0001652044")
            self.assertEqual(googl["ticker"], "GOOGL")
            self.assertEqual(googl["alt_tickers"], ["GOOG"])
            self.assertEqual(unmatched, [])

    def test_extract_raw_xbrl_facts_filters_years_and_forms(self):
        cf = {
            "facts": {
                "us-gaap": {
                    "Assets": {
                        "units": {
                            "USD": [
                                {"accn": "a1", "end": "2024-12-31", "form": "10-K", "val": 100},
                                {"accn": "a2", "end": "2015-12-31", "form": "10-K", "val": 50},
                                {"accn": "a3", "end": "2024-06-30", "form": "8-K", "val": 10},
                            ]
                        }
                    }
                }
            }
        }
        facts = extract_raw_xbrl_facts("0000320193", cf, start_year=2021, end_year=2025)
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["accession"], "a1")


    def test_verified_predecessor_rejects_filing_agent_and_accepts_corporate_successor(self):
        curr = {"entityType": "operating", "sic": "2911", "ein": "414104094", "tickers": ["XOM"], "name": "ExxonMobil Holdings Corp"}
        pred = {"entityType": "operating", "sic": "2911", "ein": "135409005", "tickers": [], "name": "EXXON MOBIL CORP"}
        agent = {"entityType": "operating", "sic": "7372", "ein": "000000000", "tickers": ["WK"], "name": "Workiva Inc"}
        non_op = {"entityType": "individual", "sic": "2911", "ein": "414104094", "tickers": ["XOM"], "name": "ExxonMobil Holdings Corp"}
        diff_sic_zero_ein = {"entityType": "operating", "sic": "9999", "ein": "000000000", "tickers": [], "name": "ExxonMobil Holdings Corp"}
        self.assertTrue(is_verified_predecessor(curr, pred))
        self.assertFalse(is_verified_predecessor(curr, agent))
        self.assertFalse(is_verified_predecessor(curr, non_op))
        self.assertFalse(is_verified_predecessor(curr, diff_sic_zero_ein))

    def test_capex_priority_and_negative_controls(self):
        # 1. Higher-priority PaymentsToAcquirePropertyPlantAndEquipment takes precedence over PaymentsToAcquireProductiveAssets
        sub = {"cik": "320193", "name": "Apple Inc.", "sic": "3571", "sicDescription": "Computers", "filings": {"recent": {
            "form": ["10-Q"], "accessionNumber": ["0000320193-25-000001"], "filingDate": ["2025-05-01"], "reportDate": ["2025-03-31"]
        }}}
        cf_both = {"facts": {
            "dei": {"DocumentFiscalYearFocus": {"units": {"pure": [{"accn": "0000320193-25-000001", "end": "2025-03-31", "val": 2025}]}},
                    "DocumentFiscalPeriodFocus": {"units": {"pure": [{"accn": "0000320193-25-000001", "end": "2025-03-31", "val": "Q1"}]}}},
            "us-gaap": {
                "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [{"accn": "0000320193-25-000001", "start": "2025-01-01", "end": "2025-03-31", "val": 2500000000}]}},
                "PaymentsToAcquireProductiveAssets": {"units": {"USD": [{"accn": "0000320193-25-000001", "start": "2025-01-01", "end": "2025-03-31", "val": 900000000}]}},
            },
        }}
        rows_both, _ = ic.build_company_rows(sub, cf_both, 2025, 2025)
        self.assertEqual(len(rows_both), 1)
        self.assertEqual(float(rows_both[0]["capex_ytd_usd_m"]), 2500.0)
        self.assertEqual(rows_both[0]["capex_basis"], "capex_ppe")

        # 2. Fallback to PaymentsToAcquireProductiveAssets when primary PP&E tag is absent
        cf_prod = {"facts": {"dei": cf_both["facts"]["dei"], "us-gaap": {
            "PaymentsToAcquireProductiveAssets": cf_both["facts"]["us-gaap"]["PaymentsToAcquireProductiveAssets"],
        }}}
        rows_prod, _ = ic.build_company_rows(sub, cf_prod, 2025, 2025)
        self.assertEqual(float(rows_prod[0]["capex_ytd_usd_m"]), 900.0)
        self.assertEqual(rows_prod[0]["capex_basis"], "capex_productive_assets")

        # 3. Negative control: negative CapEx is rejected
        cf_neg = {"facts": {"dei": cf_both["facts"]["dei"], "us-gaap": {
            "PaymentsToAcquireProductiveAssets": {"units": {"USD": [{"accn": "0000320193-25-000001", "start": "2025-01-01", "end": "2025-03-31", "val": -50000000}]}},
        }}}
        rows_neg, _ = ic.build_company_rows(sub, cf_neg, 2025, 2025)
        self.assertIsNone(rows_neg[0]["capex_ytd_usd_m"])

    def test_discover_predecessor_ciks_from_accessions(self):
        subs = {
            "filings": {
                "recent": {
                    "form": ["10-Q", "10-Q"],
                    "accessionNumber": ["0002115436-26-000020", "0000034088-26-000093"],
                    "filingDate": ["2026-11-02", "2026-08-03"],
                    "reportDate": ["2026-09-30", "2026-06-30"],
                }
            }
        }
        self.assertEqual(discover_predecessor_ciks(subs, "0002115436"), ["0000034088"])


    def test_disjoint_debt_reconciliation_prevents_double_counting_and_rejects_conflicts(self):
        # 1. Clean disjoint reconciliation: LongTermDebtAndCapitalLeaseObligationsCurrent (40) + AP (60) == LiabilitiesCurrent (100)
        # even when LongTermDebtCurrent (35) + FinanceLeaseLiabilityCurrent (5) are also disclosed!
        concepts_clean = {
            "LiabilitiesCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 100}]}},
            "LongTermDebtAndCapitalLeaseObligationsCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 40}]}},
            "LongTermDebtCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 35}]}},
            "FinanceLeaseLiabilityCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 5}]}},
            "AccountsPayableCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 60}]}},
        }
        val, tags, basis, err = ic._resolve_debt_companyfacts(concepts_clean, "a1", "2025-03-31")
        self.assertEqual(float(val), 40.0)
        self.assertEqual(basis, "additive_current_debt")
        self.assertEqual(err, "")

        # 2. Negative control: unreconciled balance sheet (40 + 50 != 100) must return None
        concepts_unreconciled = {
            "LiabilitiesCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 100}]}},
            "LongTermDebtCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 40}]}},
            "AccountsPayableCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 50}]}},
        }
        val2, _, _, err2 = ic._resolve_debt_companyfacts(concepts_unreconciled, "a1", "2025-03-31")
        self.assertIsNone(val2)
        self.assertIn("requires review", err2)

    def test_batch_deterministic_reit_capex_and_trade_ap_negative_controls(self):
        import batch_investigate as bi

        # 1. AccountsPayableTradeCurrent enables exact LiabilitiesCurrent reconciliation (Abbott-style)
        payload_debt = {
            "facts": {
                "us-gaap": {
                    "LiabilitiesCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 12462000000}]}},
                    "LongTermDebtCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 756000000}]}},
                    "ShortTermBorrowings": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 199000000}]}},
                    "AccountsPayableTradeCurrent": {"units": {"USD": [{"accn": "a1", "end": "2025-03-31", "val": 11507000000}]}},
                }
            }
        }
        rec = bi._build_record_from_payload(payload_debt, "0000001800", "a1", "2025-03-31")
        val_m, tags, basis, rule_id = bi._resolve_deterministic_for_exception(
            payload=payload_debt,
            record=rec,
            cik="0000001800",
            accession="a1",
            period_end="2025-03-31",
            quarter=1,
            metric="current_debt_usd_m",
            sector_profile="industrial",
        )
        self.assertEqual(float(val_m), 955.0)
        self.assertEqual(rule_id, "CD-SUM-002")

        # 2. REIT CapEx single-concept recovery vs negative control when both tags exist
        payload_reit = {
            "facts": {
                "us-gaap": {
                    "PaymentsForCapitalImprovements": {"units": {"USD": [{"accn": "r1", "start": "2025-01-01", "end": "2025-03-31", "val": 50000000}]}},
                }
            }
        }
        rec_reit = bi._build_record_from_payload(payload_reit, "0000034903", "r1", "2025-03-31")
        val_r, _, basis_r, rule_r = bi._resolve_deterministic_for_exception(
            payload=payload_reit,
            record=rec_reit,
            cik="0000034903",
            accession="r1",
            period_end="2025-03-31",
            quarter=1,
            metric="capex_ytd_usd_m",
            sector_profile="reit",
        )
        self.assertEqual(float(val_r), 50.0)
        self.assertEqual(rule_r, "CAPEX-REIT-001")

        # Negative control: non-REIT must not use REIT CapEx rule, and REIT with both tags must abstain
        val_ind, _, _, _ = bi._resolve_deterministic_for_exception(
            payload=payload_reit,
            record=rec_reit,
            cik="0000034903",
            accession="r1",
            period_end="2025-03-31",
            quarter=1,
            metric="capex_ytd_usd_m",
            sector_profile="industrial",
        )
        self.assertIsNone(val_ind)

        payload_reit["facts"]["us-gaap"]["PaymentsToDevelopRealEstateAssets"] = {
            "units": {"USD": [{"accn": "r1", "start": "2025-01-01", "end": "2025-03-31", "val": 25000000}]}
        }
        val_both, _, _, _ = bi._resolve_deterministic_for_exception(
            payload=payload_reit,
            record=rec_reit,
            cik="0000034903",
            accession="r1",
            period_end="2025-03-31",
            quarter=1,
            metric="capex_ytd_usd_m",
            sector_profile="reit",
        )
        self.assertIsNone(val_both)

    def test_parent_child_non_debt_reconciliation_and_adversarial_controls(self):
        # 1. Parent AccruedLiabilitiesCurrent + footnote children (STZ pattern) -> exact match
        stz_concepts = {
            "LiabilitiesCurrent": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 2689800000}]}},
            "AccountsPayableCurrent": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 960200000}]}},
            "AccruedLiabilitiesCurrent": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 854000000}]}},
            "EmployeeRelatedLiabilitiesCurrent": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 146700000}]}},
            "OperatingLeaseLiabilityCurrent": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 101900000}]}},
            "LongTermDebtCurrent": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 603600000}]}},
            "ShortTermBorrowings": {"units": {"USD": [{"accn": "s1", "end": "2026-02-28", "val": 272000000}]}},
        }
        val, tags, basis, err = ic._resolve_debt_companyfacts(stz_concepts, "s1", "2026-02-28")
        self.assertEqual(float(val), 875600000.0)
        self.assertEqual(err, "")

        # 2. ShortTermBorrowings already includes CommercialPaper (BF.B pattern) -> no double-counting
        bfb_concepts = {
            "LiabilitiesCurrent": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 1232000000}]}},
            "AccountsPayableAndOtherAccruedLiabilitiesCurrent": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 795000000}]}},
            "AccountsPayableTradeCurrent": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 214000000}]}},
            "AccruedLiabilitiesCurrent": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 581000000}]}},
            "AccruedIncomeTaxesCurrent": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 18000000}]}},
            "LongTermDebtCurrent": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 351000000}]}},
            "ShortTermBorrowings": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 68000000}]}},
            "CommercialPaper": {"units": {"USD": [{"accn": "b1", "end": "2026-04-30", "val": 68000000}]}},
        }
        val_b, _, _, err_b = ic._resolve_debt_companyfacts(bfb_concepts, "b1", "2026-04-30")
        self.assertEqual(float(val_b), 419000000.0)
        self.assertEqual(err_b, "")

        # 3. Adversarial: conflicting subsets producing different debt totals must be rejected (None)
        conflict_concepts = {
            "LiabilitiesCurrent": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 200}]}},
            "AccountsPayableCurrent": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 100}]}},
            "AccruedLiabilitiesCurrent": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 50}]}},
            "EmployeeRelatedLiabilitiesCurrent": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 10}]}},
            "LongTermDebtCurrent": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 40}]}},
            "CommercialPaper": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 10}]}},
            "ShortTermBorrowings": {"units": {"USD": [{"accn": "c1", "end": "2026-03-31", "val": 10}]}},
        }
        # Note: 40 + 10 + (100+50) = 200 AND 40 + 10 + 10 + (100+50-10)? Here 40+10+10+140=200 (granular=160 -> 220; toplevel=150 -> 40+10+150=200 AND 40+10+10+150=210)
        # Force an actual 2-debt-sum ambiguity: toplevel=150 (debt=50) vs granular=140 (debt=60)
        conflict_concepts["AccruedLiabilitiesCurrent"]["units"]["USD"][0]["val"] = 40
        # Now granular = 100 + 40 + 10 = 150 (debt 40+10=50 -> 200), toplevel = 100 + 40 = 140 (debt 40+10+10=60 -> 200)!
        val_c, _, _, err_c = ic._resolve_debt_companyfacts(conflict_concepts, "c1", "2026-03-31")
        self.assertIsNone(val_c)
        self.assertIn("conflicting", err_c)

    def test_statement_aware_cal_and_negative_controls(self):
        import statement_xbrl as sx

        bs_role = "http://example.com/role/BalanceSheet"
        cf_role = "http://example.com/role/CashFlows"
        bundle = sx.FilingStatementBundle(
            cik="0000000001",
            accession="0000000001-26-000001",
            source_dir_url="https://www.sec.gov/Archives/edgar/data/1/000000000126000001",
            bs_roles=[bs_role],
            cf_roles=[cf_role],
            role_names={bs_role: "Consolidated Balance Sheets", cf_role: "Consolidated Statements of Cash Flows"},
            pre_arcs={
                bs_role: [("LiabilitiesCurrentAbstract", "LiabilitiesCurrent", 1.0, "")],
                cf_role: [("InvestingAbstract", "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets", 1.0, "")],
            },
            cal_arcs={
                bs_role: {
                    "LiabilitiesCurrent": [
                        ("AccountsPayableCurrent", 1.0, 1.0),
                        ("OperatingLeaseLiabilityCurrent", 1.0, 2.0),
                        ("CustomShortTermNotesPayable", 1.0, 3.0),
                    ]
                }
            },
            labels={
                "CustomShortTermNotesPayable": {"label": "Short-term borrowings and current notes payable"},
            },
            facts=[
                sx.StatementFact("LiabilitiesCurrent", "us-gaap", sx.Decimal("1000000000"), "USD", "-6", None, "2026-03-31", "c1", False),
                sx.StatementFact("AccountsPayableCurrent", "us-gaap", sx.Decimal("600000000"), "USD", "-6", None, "2026-03-31", "c1", False),
                sx.StatementFact("OperatingLeaseLiabilityCurrent", "us-gaap", sx.Decimal("100000000"), "USD", "-6", None, "2026-03-31", "c1", False),
                sx.StatementFact("CustomShortTermNotesPayable", "custom", sx.Decimal("300000000"), "USD", "-6", None, "2026-03-31", "c1", False),
                sx.StatementFact("PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets", "us-gaap", sx.Decimal("84000000"), "USD", "-6", "2026-01-01", "2026-03-31", "c2", False),
            ],
        )

        # 1. Statement-aware cal decomposition recovers custom debt tag while excluding OperatingLeaseLiabilityCurrent
        res_debt = sx.verify_current_debt_from_statement(bundle, period_end="2026-03-31", sector_profile="industrial")
        self.assertEqual(res_debt["status"], "verified")
        self.assertEqual(res_debt["rule_id"], "CD-STMT-CAL-001")
        self.assertEqual(float(res_debt["value_usd_m"]), 300.0)

        # 2. Bundled CapEx + intangibles returns partial_resolution, NEVER official verified PP&E CapEx
        res_capex = sx.verify_capex_from_statement(bundle, period_end="2026-03-31", sector_profile="industrial")
        self.assertEqual(res_capex["status"], "partial_resolution")
        self.assertEqual(float(res_capex["alternative_value_usd_m"]), 84.0)

        # 3. Negative control: ambiguous combined label must abstain (unresolved)
        bundle.labels["CustomShortTermNotesPayable"]["label"] = "Accrued liabilities and short-term debt"
        res_ambig = sx.verify_current_debt_from_statement(bundle, period_end="2026-03-31", sector_profile="industrial")
        self.assertEqual(res_ambig["status"], "unresolved")


if __name__ == "__main__":
    unittest.main()
