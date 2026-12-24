"""Tests for trusted SEC evidence construction and fact-level verification."""

from decimal import Decimal
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sector_financials as sf
from ai_investigation_prototype import (
    DisclosureFact,
    EvidenceItem,
    InvestigationProposal,
    PartialResolutionDetails,
    SecFilingToolbox,
    _merge_disclosure_facts,
    _parse_xbrl_instance_facts,
    build_evidence_from_record,
    compact_disclosure_ref,
    compact_evidence_ref,
    estimate_tokens,
    investigate_with_groq,
    investigate_with_tools,
    load_groq_config,
    rank_evidence_items,
    verify_proposal,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
FORD_2025_Q1_DIR = REPO_ROOT / "Automaker_SEC_Filtered" / "2025q2"
FORD_2026_Q1_DIR = REPO_ROOT / "FilingSignal-Debug-8fe1ad7" / "sector-march-reconstruction"
SETTINGS = {"sic_codes": {"3711"}, "start_year": 2025, "end_year": 2026}


def _load_ford_record(folder: Path, adsh: str) -> dict:
    if not folder.exists():
        raise unittest.SkipTest(f"Local SEC fixture not available in CI: {folder}")
    for rec in sf.read_quarter(folder, SETTINGS):
        if rec["adsh"] == adsh:
            return rec
    raise AssertionError(f"{adsh} not found in {folder}")


class TrustedSECEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ford_2025_q1 = _load_ford_record(FORD_2025_Q1_DIR, "0000037996-25-000072")
        cls.ford_2026_q1 = _load_ford_record(FORD_2026_Q1_DIR, "0000037996-26-000086")

    def test_real_ford_2025_q1_bulk_filing_accepted(self):
        evidence = build_evidence_from_record(self.ford_2025_q1, "Automaker_SEC_Filtered/2025q2")
        ind_id = "0000037996-25-000072|2025-03-31|DebtCurrent|us-gaap/2024|BusinessSegments=CompanyExcludingFordCredit;ConsolidationItems=OperatingSegments;|0"
        cap_id = "0000037996-25-000072|2025-03-31|DebtCurrent|us-gaap/2024|BusinessSegments=FordCredit;ConsolidationItems=OperatingSegments;|0"
        self.assertIn(ind_id, evidence)
        self.assertIn(cap_id, evidence)

        proposal = InvestigationProposal(
            accession="0000037996-25-000072",
            period_end="2025-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("54440"),
            evidence_ids=[ind_id, cap_id],
        )
        res = verify_proposal(proposal, evidence, self.ford_2025_q1)
        self.assertEqual(res.decision, "accept_for_human_review")
        self.assertEqual(res.verified_value_usd_m, Decimal("54440"))

    def test_ford_2026_q1_correct_source_evidence_accepted(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        self.assertEqual(evidence[ind_id].value, Decimal("3268000000"))
        self.assertEqual(evidence[cap_id].value, Decimal("47523000000"))
        self.assertEqual(evidence[ind_id].version, "us-gaap/2025")

        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=[ind_id, cap_id],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1)
        self.assertEqual(res.decision, "accept_for_human_review")
        self.assertEqual(res.verified_value_usd_m, Decimal("50791"))
        self.assertEqual(res.reconciliation_basis, "segment_partition_debt")

    def test_same_tag_with_incorrect_business_dimension_rejected(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        wrong_dim_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=Eliminations;|0"
        evidence[wrong_dim_id] = EvidenceItem(
            evidence_id=wrong_dim_id,
            cik="0000037996",
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            concept="DebtCurrent",
            version="us-gaap/2025",
            dimensions="BusinessSegments=Eliminations;",
            quarters=0,
            value=Decimal("0"),
            unit="USD",
        )
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=[ind_id, wrong_dim_id],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1)
        self.assertEqual(res.decision, "reject")

    def test_altered_financial_amount_rejected(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        evidence[ind_id] = evidence[ind_id].model_copy(update={"value": Decimal("3269000000")})

        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=[ind_id, cap_id],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1)
        self.assertEqual(res.decision, "reject")
        self.assertIn("altered value", res.reason)

    def test_incorrect_unit_or_reporting_period_rejected(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"

        bad_unit = dict(evidence)
        bad_unit[ind_id] = evidence[ind_id].model_copy(update={"unit": "EUR"})
        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=[ind_id, cap_id],
        )
        res_unit = verify_proposal(proposal, bad_unit, self.ford_2026_q1)
        self.assertEqual(res_unit.decision, "reject")
        self.assertIn("unit", res_unit.reason)

        bad_period = dict(evidence)
        bad_period[ind_id] = evidence[ind_id].model_copy(update={"period_end": "2025-12-31"})
        res_period = verify_proposal(proposal, bad_period, self.ford_2026_q1)
        self.assertEqual(res_period.decision, "reject")
        self.assertIn("period_end", res_period.reason)

    def test_overlapping_debt_components_rejected(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        extra_id = "0000037996-26-000086|2026-03-31|LongTermDebtAndCapitalLeaseObligations|us-gaap/2025|BusinessSegments=FordCredit;|0"
        evidence[extra_id] = EvidenceItem(
            evidence_id=extra_id,
            cik="0000037996",
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            concept="LongTermDebtAndCapitalLeaseObligations",
            version="us-gaap/2025",
            dimensions="BusinessSegments=FordCredit;",
            quarters=0,
            value=Decimal("90008000000"),
            unit="USD",
        )
        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=[ind_id, cap_id, extra_id],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1)
        self.assertEqual(res.decision, "reject")
        self.assertIn("overlapping debt components", res.reason)

    def test_taxonomy_version_collision_preserved_without_overwrite(self):
        rec = {
            "cik": "0000037996",
            "adsh": "0000037996-26-000086",
            "period": "20260331",
            "lines": [
                {"stmt": "BS", "tag": "DebtCurrent", "version": "us-gaap/2025", "plabel": "Debt payable", "report": "4", "line": "10"},
                {"stmt": "BS", "tag": "DebtCurrent", "version": "0000037996-26-000086", "plabel": "Custom debt", "report": "4", "line": "11"},
            ],
            "facts": {},
            "scoped_facts": {
                "DebtCurrent|us-gaap/2025|0|BusinessSegments=FordCredit;": ["47523000000"],
                "DebtCurrent|0000037996-26-000086|0|BusinessSegments=FordCredit;": ["47500000000"],
            },
        }
        evidence = build_evidence_from_record(rec, "test")
        gaap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        custom_id = "0000037996-26-000086|2026-03-31|DebtCurrent|0000037996-26-000086|BusinessSegments=FordCredit;|0"
        self.assertIn(gaap_id, evidence)
        self.assertIn(custom_id, evidence)
        self.assertEqual(evidence[gaap_id].value, Decimal("47523000000"))
        self.assertEqual(evidence[custom_id].value, Decimal("47500000000"))

    def test_conflicting_financial_values_surfaced_and_rejected(self):
        rec = {
            "cik": "0000037996",
            "adsh": "0000037996-26-000086",
            "period": "20260331",
            "lines": [
                {"stmt": "BS", "tag": "DebtCurrent", "version": "us-gaap/2025", "plabel": "Debt payable", "report": "4", "line": "10"},
            ],
            "facts": {},
            "scoped_facts": {
                "DebtCurrent|us-gaap/2025|0|BusinessSegments=FordCredit;": ["47523000000", "47599000000"],
            },
        }
        evidence = build_evidence_from_record(rec, "test")
        eid = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        self.assertIn(eid, evidence)
        self.assertTrue(evidence[eid].conflict)
        self.assertIsNone(evidence[eid].value)
        self.assertEqual(evidence[eid].candidate_values, [Decimal("47523000000"), Decimal("47599000000")])

        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=[eid],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1)
        self.assertEqual(res.decision, "reject")
        self.assertIn("conflicting source values", res.reason)

    def test_multiple_presentation_references_preserved(self):
        rec = {
            "cik": "0000037996",
            "adsh": "0000037996-26-000086",
            "period": "20260331",
            "lines": [
                {"stmt": "BS", "tag": "CashAndCashEquivalentsAtCarryingValue", "version": "us-gaap/2025", "plabel": "Cash and cash equivalents", "report": "4", "line": "2"},
                {"stmt": "CF", "tag": "CashAndCashEquivalentsAtCarryingValue", "version": "us-gaap/2025", "plabel": "Cash at end of period", "report": "6", "line": "42"},
            ],
            "facts": {"CashAndCashEquivalentsAtCarryingValue|us-gaap/2025|0": ["17649000000"]},
            "scoped_facts": {},
        }
        evidence = build_evidence_from_record(rec, "sec_fsds")
        eid = "0000037996-26-000086|2026-03-31|CashAndCashEquivalentsAtCarryingValue|us-gaap/2025|undimensioned|0"
        item = evidence[eid]
        self.assertEqual(item.source_refs, ["sec_fsds#0000037996-26-000086:R4:L2", "sec_fsds#0000037996-26-000086:R6:L42"])
        self.assertIn("BS: Cash and cash equivalents", item.statement_label)
        self.assertIn("CF: Cash at end of period", item.statement_label)


class AbstentionAndGroundingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ford_2026_q1 = _load_ford_record(FORD_2026_Q1_DIR, "0000037996-26-000086")

    def test_missing_evidence_rejects_numerical_proposal(self):
        with self.assertRaises(ValidationError):
            InvestigationProposal(
                accession="0000037996-26-000086",
                period_end="2026-03-31",
                metric="current_debt_usd_m",
                status="resolved_candidate",
                proposed_value=Decimal("50791"),
                evidence_ids=[],
            )
        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=["hallucinated_ref"],
        )
        res = verify_proposal(proposal, {}, self.ford_2026_q1)
        self.assertEqual(res.decision, "reject")
        self.assertIn("missing evidence_id", res.reason)

    def test_paccar_insufficient_evidence_abstains(self):
        paccar_rec = {
            "cik": "0000075362",
            "accession": "0001193125-26-057025",
            "period_end": "2025-12-31",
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
        evidence = build_evidence_from_record(paccar_rec, "sector_fsds")
        eid = "0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0"
        proposal = InvestigationProposal(
            accession="0001193125-26-057025",
            period_end="2025-12-31",
            metric="current_debt_usd_m",
            status="insufficient_evidence",
            evidence_ids=[eid],
        )
        res = verify_proposal(proposal, evidence, paccar_rec)
        self.assertEqual(res.decision, "abstain")

    def test_phillips_66_combined_expenditure_abstains_under_ppe_definition(self):
        psx_rec = {
            "cik": "0001534701",
            "accession": "0001534701-26-000006",
            "period_end": "2025-12-31",
            "lines": [
                {"stmt": "CF", "tag": "CapitalExpendituresAndInvestments", "version": "0001534701-26-000006", "plabel": "Capital expenditures and investments", "report": "7", "line": "21"},
            ],
            "facts": {"CapitalExpendituresAndInvestments|0001534701-26-000006|4": ["2233000000"]},
            "scoped_facts": {},
        }
        evidence = build_evidence_from_record(psx_rec, "sector_fsds")
        eid = "0001534701-26-000006|2025-12-31|CapitalExpendituresAndInvestments|0001534701-26-000006|undimensioned|4"
        proposal = InvestigationProposal(
            accession="0001534701-26-000006",
            period_end="2025-12-31",
            metric="capex_ytd_usd_m",
            status="policy_review_required",
            evidence_ids=[eid],
        )
        res = verify_proposal(proposal, evidence, psx_rec, quarter=4)
        self.assertEqual(res.decision, "abstain")

    def test_cross_company_evidence_rejected(self):
        evidence = {
            "other_co": EvidenceItem(
                evidence_id="other_co",
                cik="0000075362",
                accession="0001193125-26-057025",
                period_end="2026-03-31",
                concept="DebtCurrent",
                version="us-gaap/2025",
                dimensions="BusinessSegments=CompanyExcludingFordCredit;",
                quarters=0,
                value=Decimal("3268000000"),
                unit="USD",
            )
        }
        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            evidence_ids=["other_co"],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1)
        self.assertEqual(res.decision, "reject")
        self.assertIn("filing/CIK mismatch", res.reason)


class GroqIntegrationUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ford_2026_q1 = _load_ford_record(FORD_2026_Q1_DIR, "0000037996-26-000086")

    def test_model_configurable_via_env_var(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key", "GROQ_MODEL": "custom/model-1b"}):
            key, model = load_groq_config()
            self.assertEqual(key, "test-key")
            self.assertEqual(model, "custom/model-1b")

    def test_rate_limit_429_retries_and_handles_failure_gracefully(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        err = HTTPError("https://api.groq.com", 429, "Too Many Requests", {"Retry-After": "0"}, io.BytesIO(b"rate limited"))
        with patch("ai_investigation_prototype.urlopen", side_effect=[err, err, err]), \
             patch("ai_investigation_prototype.time.sleep"):
            out = investigate_with_groq(
                "0000037996-26-000086", "2026-03-31", "current_debt_usd_m",
                evidence, self.ford_2026_q1, api_key="test-key",
            )
        self.assertIsNone(out.proposal)
        self.assertIn("Groq HTTP 429", out.error)

    def test_toolbox_caches_disclosures_and_restricts_scope(self):
        paccar_rec = {
            "cik": "0000075362",
            "adsh": "0001193125-26-057025",
            "period": "20251231",
            "lines": [{"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper and bank loans", "report": "4", "line": "27"}],
            "facts": {},
            "scoped_facts": {"CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"]},
        }
        calls = []

        def fake_fetch(url):
            calls.append(url)
            if url.endswith("FilingSummary.xml"):
                return "<Report><ShortName>Annual Maturities of Financial Services Borrowings</ShortName><HtmlFileName>R80.htm</HtmlFileName></Report>"
            return "<table><tr><th>2026</th><td>8,289.9</td></tr></table>"

        tb = SecFilingToolbox(paccar_rec, "sec_public", sec_fetcher=fake_fetch)
        tb.search_filing_disclosures("maturities")
        tb.search_filing_disclosures("maturities")
        self.assertEqual(len(calls), 2)  # FilingSummary.xml + R80.htm fetched once each

        mismatch = investigate_with_tools("0000037996-26-000086", "2026-03-31", "current_debt_usd_m", tb, api_key="k")
        self.assertIn("scope mismatch", mismatch.error)

    def test_tool_loop_respects_max_iters_and_separate_final_request(self):
        paccar_rec = {
            "cik": "0000075362",
            "adsh": "0001193125-26-057025",
            "period": "20251231",
            "lines": [{"stmt": "BS", "tag": "CommercialPaperAndBankLoans", "version": "0001193125-26-057025", "plabel": "Commercial paper and bank loans", "report": "4", "line": "27"}],
            "facts": {},
            "scoped_facts": {"CommercialPaperAndBankLoans|0001193125-26-057025|0|BusinessSegments=FinancialServices;": ["4989500000"]},
        }
        tb = SecFilingToolbox(
            paccar_rec,
            "sec_public",
            sec_fetcher=lambda u: "<Report><ShortName>Annual Maturities</ShortName><HtmlFileName>R80.htm</HtmlFileName></Report>"
            if u.endswith("FilingSummary.xml") else "<table><tr><td>2026</td><td>8,289.9</td></tr></table>",
        )
        eid = "0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0"
        tool_resp = {
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            "choices": [{"message": {"role": "assistant", "tool_calls": [
                {"id": "tc1", "function": {"name": "search_filing_disclosures", "arguments": '{"query": "maturities"}'}},
                {"id": "tc2", "function": {"name": "get_financial_facts", "arguments": "{}"}},
            ]}}],
        }
        final_resp = {
            "usage": {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
            "choices": [{"message": {"role": "assistant", "content": json.dumps({
                "accession": "0001193125-26-057025",
                "period_end": "2025-12-31",
                "metric": "current_debt_usd_m",
                "scope": "consolidated",
                "status": "insufficient_evidence",
                "proposed_value": None,
                "units": "USD_M",
                "evidence_ids": [eid],
                "explanation": "2026 maturities are principal only for Financial Services.",
            })}}],
        }
        with patch("ai_investigation_prototype._post_groq_chat", side_effect=[tool_resp, final_resp]), \
             patch("ai_investigation_prototype.time.sleep"):
            out = investigate_with_tools("0001193125-26-057025", "2025-12-31", "current_debt_usd_m", tb, max_tool_iters=1, api_key="k")
        self.assertEqual(len(out.tool_trace), 2)
        self.assertEqual(out.verification.decision, "abstain")
        self.assertEqual(out.total_tokens, 370)

    def test_invalid_tool_arguments_and_unauthorized_tool_handled_gracefully(self):
        paccar_rec = {
            "cik": "0000075362", "adsh": "0001193125-26-057025", "period": "20251231",
            "lines": [], "facts": {}, "scoped_facts": {},
        }
        tb = SecFilingToolbox(paccar_rec, "sec_public", sec_fetcher=lambda u: "<FilingSummary></FilingSummary>")
        bad_tool_resp = {
            "usage": {"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65},
            "choices": [{"message": {"role": "assistant", "tool_calls": [
                {"id": "tc1", "function": {"name": "search_filing_disclosures", "arguments": "{not valid json"}},
                {"id": "tc2", "function": {"name": "get_financial_facts", "arguments": '{"concept_filter": 123}'}},
                {"id": "tc3", "function": {"name": "drop_database", "arguments": "{}"}},
            ]}}],
        }
        final_resp = {
            "usage": {"prompt_tokens": 80, "completion_tokens": 30, "total_tokens": 110},
            "choices": [{"message": {"role": "assistant", "content": json.dumps({
                "accession": "0001193125-26-057025", "period_end": "2025-12-31", "metric": "current_debt_usd_m",
                "scope": "consolidated", "status": "insufficient_evidence", "proposed_value": None,
                "units": "USD_M", "evidence_ids": [], "explanation": "No evidence.",
            })}}],
        }
        with patch("ai_investigation_prototype._post_groq_chat", side_effect=[bad_tool_resp, final_resp]), \
             patch("ai_investigation_prototype.time.sleep"):
            out = investigate_with_tools("0001193125-26-057025", "2025-12-31", "current_debt_usd_m", tb, max_tool_iters=1, api_key="k")
        self.assertEqual(out.error, "")
        self.assertEqual(len(out.tool_trace), 3)
        self.assertEqual(out.verification.decision, "abstain")

    def test_timeout_and_rate_limit_recovery_succeeds_on_retry(self):
        from ai_investigation_prototype import _post_groq_chat
        err_429 = HTTPError("https://api.groq.com", 429, "Too Many Requests", {"Retry-After": "0"}, io.BytesIO(b"limit"))
        ok_body = json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode("utf-8")

        class _Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return ok_body

        with patch("ai_investigation_prototype.urlopen", side_effect=[TimeoutError("timed out"), err_429, _Resp()]), \
             patch("ai_investigation_prototype.time.sleep"):
            res = _post_groq_chat({"model": "qwen/qwen3.8-27b"}, "k", max_retries=3)
        self.assertIn("choices", res)

    def test_false_acceptance_blocked_when_llm_forces_value_on_unresolved_case(self):
        oshkosh_rec = {
            "cik": "0000775158", "adsh": "0000950170-23-036332", "period": "20230630",
            "lines": [{"stmt": "BS", "tag": "LongTermDebtNoncurrent", "version": "us-gaap/2023", "plabel": "Long-term debt", "report": "4", "line": "26"}],
            "facts": {"LongTermDebtNoncurrent|us-gaap/2023|0": ["597300000"]},
            "scoped_facts": {},
        }
        tb = SecFilingToolbox(oshkosh_rec, "sec_public")
        eid = "0000950170-23-036332|2023-06-30|LongTermDebtNoncurrent|us-gaap/2023|undimensioned|0"
        forced_final = {
            "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
            "choices": [{"message": {"role": "assistant", "content": json.dumps({
                "accession": "0000950170-23-036332", "period_end": "2023-06-30", "metric": "current_debt_usd_m",
                "scope": "consolidated", "status": "resolved_candidate", "proposed_value": "597.3",
                "units": "USD_M", "evidence_ids": [eid], "explanation": "Wrongly used noncurrent debt.",
            })}}],
        }
        with patch("ai_investigation_prototype._post_groq_chat", side_effect=[
            {"usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}, "choices": [{"message": {"role": "assistant", "content": "done"}}]},
            forced_final,
        ]):
            out = investigate_with_tools("0000950170-23-036332", "2023-06-30", "current_debt_usd_m", tb, api_key="k")
        self.assertEqual(out.verification.decision, "reject")
        self.assertIn("deterministic reconciliation failed", out.verification.reason)


class TokenEfficientRetrievalAndSafeguardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ford_2026_q1 = _load_ford_record(FORD_2026_Q1_DIR, "0000037996-26-000086")

    def test_ranking_uses_phrases_metric_context_labels_and_preserves_groups(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        groups = rank_evidence_items(
            evidence,
            query="FordCredit",
            metric="current_debt_usd_m",
            quarter=1,
            record=self.ford_2026_q1,
        )
        self.assertTrue(len(groups) >= 1)
        top_group_ids = {item.evidence_id for item in groups[0]}
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        self.assertIn(ind_id, top_group_ids)
        self.assertIn(cap_id, top_group_ids)

    def test_compact_refs_omit_bloat_while_toolbox_retains_complete_metadata(self):
        tb = SecFilingToolbox(self.ford_2026_q1, "sector-march-reconstruction", metric="current_debt_usd_m", quarter=1)
        res = tb.get_financial_facts("")
        self.assertTrue(len(res["facts"]) > 0)
        first_ref = res["facts"][0]
        self.assertIn("evidence_id", first_ref)
        self.assertIn("concept", first_ref)
        self.assertIn("label", first_ref)
        self.assertNotIn("cik", first_ref)
        self.assertNotIn("source_refs", first_ref)
        # Complete metadata retained in tb.evidence for verify_proposal
        full_item = tb.evidence[first_ref["evidence_id"]]
        self.assertEqual(full_item.cik, "0000037996")
        self.assertTrue(len(full_item.source_refs) >= 1)

    def test_configurable_token_budgets_enforced_across_all_tool_calls(self):
        tb = SecFilingToolbox(
            self.ford_2026_q1,
            "sector-march-reconstruction",
            metric="current_debt_usd_m",
            quarter=1,
            sec_fetcher=lambda u: "<Report><ShortName>Debt and Borrowings</ShortName><HtmlFileName>R10.htm</HtmlFileName></Report>"
            if u.endswith("FilingSummary.xml") else "<table><tr><td>Debt</td><td>50,791</td></tr></table>" * 20,
        )
        with patch.dict(os.environ, {"GROQ_TOOL_TOKEN_BUDGET": "450", "GROQ_PROMPT_TOKEN_BUDGET": "900"}):
            tb2 = SecFilingToolbox(
                self.ford_2026_q1,
                "sector-march-reconstruction",
                metric="current_debt_usd_m",
                quarter=1,
                sec_fetcher=tb._fetcher,
            )
            r1 = tb2.get_financial_facts("")
            r2 = tb2.search_filing_disclosures("debt")
            r3 = tb2.get_financial_facts("")
            self.assertLessEqual(tb2.tool_tokens_used, 450)
            self.assertTrue(r1.get("truncated") or r3.get("budget_exhausted") or r2.get("disclosures") == [])
            self.assertLessEqual(estimate_tokens(r1) + estimate_tokens(r2), 450)

    def test_http_413_reduces_context_before_retrying_and_recovers(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        seen_sizes: list[int] = []
        err_413 = HTTPError("https://api.groq.com", 413, "Payload Too Large", {}, io.BytesIO(b"request too large"))
        ok_body = json.dumps({
            "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            "choices": [{"message": {"content": json.dumps({
                "accession": "0000037996-26-000086",
                "period_end": "2026-03-31",
                "metric": "current_debt_usd_m",
                "scope": "consolidated",
                "status": "resolved_candidate",
                "proposed_value": "50791",
                "units": "USD_M",
                "evidence_ids": [ind_id, cap_id],
                "explanation": "Reconciled after 413 reduction.",
            })}}],
        }).encode("utf-8")

        class _Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return ok_body

        def fake_urlopen(req, timeout=60):
            seen_sizes.append(len(req.data))
            if len(seen_sizes) == 1:
                raise err_413
            return _Resp()

        with patch("ai_investigation_prototype.urlopen", side_effect=fake_urlopen):
            out = investigate_with_groq(
                "0000037996-26-000086", "2026-03-31", "current_debt_usd_m",
                evidence, self.ford_2026_q1, quarter=1,
                notes="extra context " * 200, api_key="test-key",
            )
        self.assertEqual(out.error, "")
        self.assertEqual(len(seen_sizes), 2)
        self.assertLess(seen_sizes[1], seen_sizes[0])
        self.assertEqual(out.verification.decision, "accept_for_human_review")

    def test_http_429_defers_until_capacity_reset_header(self):
        from ai_investigation_prototype import _post_groq_chat
        err_429 = HTTPError(
            "https://api.groq.com",
            429,
            "Too Many Requests",
            {"x-ratelimit-reset-tokens": "1m5.5s"},
            io.BytesIO(b"rate limit"),
        )
        ok_body = json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode("utf-8")

        class _Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return ok_body

        sleep_calls: list[float] = []
        with patch("ai_investigation_prototype.urlopen", side_effect=[err_429, _Resp()]), \
             patch("ai_investigation_prototype.time.sleep", side_effect=lambda s: sleep_calls.append(s)):
            res = _post_groq_chat({"model": "qwen/qwen3.8-27b"}, "k", max_retries=2, max_retry_wait=120.0)
        self.assertIn("choices", res)
        self.assertEqual(len(sleep_calls), 1)
        self.assertAlmostEqual(sleep_calls[0], 65.5, places=1)


class FootnoteDisclosureExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw_2026_q1 = REPO_ROOT / "Raw_SEC" / "2026q1"
        if not raw_2026_q1.exists():
            raise unittest.SkipTest("Local Raw_SEC/2026q1 fixture not available in CI")
        cls.records = {}
        if raw_2026_q1.exists():
            wanted = {"0001193125-26-057025", "0001534504-26-000010", "0001534701-26-000006"}
            for rec in sf.read_quarter(raw_2026_q1, {"sic_codes": {"3711", "2911"}, "start_year": 2025, "end_year": 2025}):
                if rec["adsh"] in wanted:
                    cls.records[rec["adsh"]] = rec

    def test_genuine_paccar_footnote_xbrl_priority_zero_vs_missing_and_compact_refs(self):
        rec = self.records["0001193125-26-057025"]
        r80_html = """
        <table>
          <tr><th class="tl" colspan="3">Annual Maturities of Financial Services Borrowings (Principal) ($ in millions)</th></tr>
          <tr><th class="th">Maturity</th><th class="th">Dec. 31, 2025</th><th class="th">Dec. 31, 2024</th></tr>
          <tr><td class="pl" colspan="3">Financial Services</td></tr>
          <tr onclick="top.Show.showAR(this, 'defref_us-gaap_LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths', window)">
            <td class="pl">2026 Maturities</td>
            <td class="nump"><ix:nonFraction name="us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths" scale="6">8,289.9</ix:nonFraction></td>
            <td class="nump">0</td>
          </tr>
          <tr><td class="pl">2026 Maturities</td><td class="nump">8,289.9</td><td class="nump">-</td></tr>
          <tr><td class="pl">Unamortized Discount</td><td class="nump">—</td><td class="nump">$0</td></tr>
        </table>
        """

        def fake_fetch(url):
            if url.endswith("FilingSummary.xml"):
                return "<Report><ShortName>Annual Maturities of Financial Services Borrowings</ShortName><HtmlFileName>R80.htm</HtmlFileName></Report>"
            return r80_html

        tb = SecFilingToolbox(rec, "sec_edgar", sec_fetcher=fake_fetch, metric="current_debt_usd_m", quarter=4)
        res = tb.search_filing_disclosures("maturities borrowings")
        sfacts = res["structured_facts"]
        self.assertTrue(len(sfacts) >= 3)

        # XBRL-tagged fact prioritized over duplicate untagged HTML row
        mat_2025 = [f for f in sfacts if f["row_label"] == "2026 Maturities" and f["period"] == "Dec. 31, 2025"]
        self.assertEqual(len(mat_2025), 1)
        self.assertEqual(mat_2025[0]["extraction_method"], "xbrl_tagged")
        self.assertEqual(mat_2025[0]["concept"], "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths")
        self.assertEqual(mat_2025[0]["value"], "8289.9")
        self.assertEqual(mat_2025[0]["scale"], 1000000)
        self.assertEqual(mat_2025[0]["dimensions"], "Section=Financial Services;")
        self.assertIn("principal", mat_2025[0]["measurement_basis"])
        self.assertIn("sec_edgar#0001193125-26-057025:R80.htm:", mat_2025[0]["source_ref"])

        # Explicit zero ($0 / 0) vs missing (—)
        zero_fact = [f for f in sfacts if f["row_label"] == "Unamortized Discount" and f["period"] == "Dec. 31, 2024"][0]
        missing_fact = [f for f in sfacts if f["row_label"] == "Unamortized Discount" and f["period"] == "Dec. 31, 2025"][0]
        self.assertEqual(zero_fact["value"], "0")
        self.assertNotIn("missing", zero_fact)
        self.assertIsNone(missing_fact["value"])
        self.assertTrue(missing_fact["missing"])

    def test_genuine_pbf_energy_ambiguous_headers_and_conflicting_values(self):
        rec = self.records["0001534504-26-000010"]
        r42_html = """
        <table>
          <tr><th class="tl" colspan="3">Debt and Credit Facilities ($ in millions)</th></tr>
          <tr><th class="th">Facility</th><th class="th">2025</th><th class="th">Total</th></tr>
          <tr><td class="pl">Revolving Credit Facility</td><td class="nump">125.0</td><td class="nump">125.0</td></tr>
          <tr><td class="pl">Revolving Credit Facility</td><td class="nump">140.0</td><td class="nump">140.0</td></tr>
        </table>
        """

        def fake_fetch(url):
            if url.endswith("FilingSummary.xml"):
                return "<Report><ShortName>Debt and Credit Facilities</ShortName><HtmlFileName>R42.htm</HtmlFileName></Report>"
            return r42_html

        tb = SecFilingToolbox(rec, "sec_edgar", sec_fetcher=fake_fetch, metric="current_debt_usd_m", quarter=4)
        facts = tb.extract_disclosure_facts("debt")
        self.assertTrue(len(facts) >= 1)
        self.assertTrue(all(f.ambiguous_header for f in facts))
        conflicting = [f for f in facts if f.conflict]
        self.assertTrue(len(conflicting) >= 1)
        self.assertIsNone(conflicting[0].value)
        self.assertEqual(conflicting[0].candidate_values, [Decimal("125000000.0"), Decimal("140000000.0")])

    def test_genuine_phillips_66_xbrl_instance_and_footnote_table_extraction(self):
        rec = self.records["0001534701-26-000006"]
        xml_instance = """<?xml version="1.0" encoding="UTF-8"?>
        <xbrl xmlns="http://www.xbrl.org/2003/instance"
              xmlns:us-gaap="http://fasb.org/us-gaap/2025"
              xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
          <context id="c_refining">
            <entity><segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">psx:RefiningSegmentMember</xbrldi:explicitMember></segment></entity>
            <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period>
          </context>
          <unit id="u_usd"><measure>iso4217:USD</measure></unit>
          <us-gaap:PaymentsToAcquirePropertyPlantAndEquipment contextRef="c_refining" unitRef="u_usd">1200000000</us-gaap:PaymentsToAcquirePropertyPlantAndEquipment>
          <us-gaap:DebtCurrent contextRef="c_refining" unitRef="u_usd">0</us-gaap:DebtCurrent>
        </xbrl>
        """
        xbrl_facts = _parse_xbrl_instance_facts(xml_instance, rec["adsh"], rec["cik"].zfill(10), "sec_edgar", "psx-20251231_htm.xml")
        self.assertEqual(len(xbrl_facts), 2)
        capex_f = [f for f in xbrl_facts if f.concept == "PaymentsToAcquirePropertyPlantAndEquipment"][0]
        zero_debt_f = [f for f in xbrl_facts if f.concept == "DebtCurrent"][0]
        self.assertEqual(capex_f.value, Decimal("1200000000"))
        self.assertEqual(capex_f.period, "2025-01-01..2025-12-31")
        self.assertIn("StatementBusinessSegmentsAxis=RefiningSegmentMember;", capex_f.dimensions)
        self.assertTrue(zero_debt_f.is_explicit_zero)
        self.assertFalse(zero_debt_f.is_missing)


class VerificationRegistryAndPartialResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ford_2026_q1 = _load_ford_record(FORD_2026_Q1_DIR, "0000037996-26-000086")
        raw_2026_q1 = REPO_ROOT / "Raw_SEC" / "2026q1"
        if not raw_2026_q1.exists():
            raise unittest.SkipTest("Local Raw_SEC/2026q1 fixture not available in CI")
        cls.records = {}
        if raw_2026_q1.exists():
            wanted = {"0001193125-26-057025", "0001534504-26-000010"}
            for rec in sf.read_quarter(raw_2026_q1, {"sic_codes": {"3711", "2911"}, "start_year": 2025, "end_year": 2025}):
                if rec["adsh"] in wanted:
                    cls.records[rec["adsh"]] = rec

    def test_ford_registered_rule_cd_sum_002_validates_and_traces(self):
        evidence = build_evidence_from_record(self.ford_2026_q1, "sector-march-reconstruction")
        ind_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=CompanyExcludingFordCredit;|0"
        cap_id = "0000037996-26-000086|2026-03-31|DebtCurrent|us-gaap/2025|BusinessSegments=FordCredit;|0"
        proposal = InvestigationProposal(
            accession="0000037996-26-000086",
            period_end="2026-03-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("50791"),
            rule_id="CD-SUM-002",
            rule_version="1.0.0",
            evidence_ids=[ind_id, cap_id],
        )
        res = verify_proposal(proposal, evidence, self.ford_2026_q1, quarter=1)
        self.assertEqual(res.decision, "accept_for_human_review")
        self.assertEqual(res.rule_id, "CD-SUM-002")
        self.assertEqual(res.rule_version, "1.0.0")
        self.assertEqual(res.verified_value_usd_m, Decimal("50791"))
        self.assertTrue(len(res.calculation_trace.get("accounting_references", [])) >= 1)
        self.assertTrue(res.calculation_trace["precondition_checks"]["leases_checked"])

        # Unknown rule or version mismatch rejected
        bad_rule = proposal.model_copy(update={"rule_id": "CD-UNKNOWN-999"})
        self.assertEqual(verify_proposal(bad_rule, evidence, self.ford_2026_q1, quarter=1).decision, "reject")

    def test_paccar_partial_resolution_documented_without_inventing_consolidated_total(self):
        rec = self.records["0001193125-26-057025"]
        evidence = build_evidence_from_record(rec, "Raw_SEC/2026q1")
        cp_id = "0001193125-26-057025|2025-12-31|CommercialPaperAndBankLoans|0001193125-26-057025|BusinessSegments=FinancialServices;|0"
        np_id = "0001193125-26-057025|2025-12-31|NotesPayable|us-gaap/2025|BusinessSegments=FinancialServices;|0"

        # Exact resolution under CD-SUM-002 fails because Truck/Parts/Other current debt is missing
        exact_prop = InvestigationProposal(
            accession="0001193125-26-057025",
            period_end="2025-12-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("15636.3"),
            rule_id="CD-SUM-002",
            rule_version="1.0.0",
            evidence_ids=[cp_id, np_id],
        )
        self.assertEqual(verify_proposal(exact_prop, evidence, rec, quarter=4).decision, "reject")

        # Partial resolution documents justified segment figure & uncertainty
        partial_prop = InvestigationProposal(
            accession="0001193125-26-057025",
            period_end="2025-12-31",
            metric="current_debt_usd_m",
            status="partial_resolution",
            rule_id="CD-SUM-002",
            rule_version="1.0.0",
            evidence_ids=[cp_id, np_id],
            partial_resolution=PartialResolutionDetails(
                alternative_value_usd_m=Decimal("15636.3"),
                measurement_basis="financial_services_segment_borrowings_only",
                calculation="4989.5 + 10646.8 = 15636.3 USD_M",
                assumptions=["Financial Services borrowings represent captive-finance short-term/notes obligations only."],
                source_refs=[evidence[cp_id].source_ref, evidence[np_id].source_ref],
                uncertainty="Excludes Truck, Parts and Other segment current debt; cannot establish consolidated current debt.",
            ),
        )
        res = verify_proposal(partial_prop, evidence, rec, quarter=4)
        self.assertEqual(res.decision, "partial_resolution")
        self.assertIsNone(res.verified_value_usd_m)
        self.assertTrue(res.calculation_trace["excluded_from_official_metrics"])

    def test_pbf_energy_lease_precondition_and_principal_vs_carrying_reconciliation(self):
        rec = self.records["0001534504-26-000010"]
        evidence = build_evidence_from_record(rec, "Raw_SEC/2026q1")
        lease_id = "0001534504-26-000010|2025-12-31|OperatingLeaseLiabilityCurrent|us-gaap/2025|undimensioned|0"
        ltd_id = "0001534504-26-000010|2025-12-31|LongTermDebtNoncurrent|us-gaap/2025|undimensioned|0"

        # ASC 842 precondition blocks operating lease liability as current debt
        bad_lease_prop = InvestigationProposal(
            accession="0001534504-26-000010",
            period_end="2025-12-31",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("184.4"),
            rule_id="CD-DIRECT-001",
            rule_version="1.0.0",
            evidence_ids=[lease_id],
        )
        lease_res = verify_proposal(bad_lease_prop, evidence, rec, quarter=4)
        self.assertEqual(lease_res.decision, "reject")
        self.assertIn("ASC 842", lease_res.reason)

        # Conflicting principal (2201.6M) vs carrying (2148.3M) in footnote -> CD-MATURITY-003 blocks exact, partial_resolution reconciles 53.3M gap
        conflict_df = DisclosureFact(
            fact_id="pbf_debt_conflict",
            accession="0001534504-26-000010",
            cik="0001534504",
            extraction_method="xbrl_tagged",
            concept="DebtInstrumentCarryingAmount",
            row_label="Long-term debt, gross vs carrying",
            period="Dec. 31, 2025",
            unit="USD",
            scale=1000000,
            measurement_basis="principal vs carrying value",
            conflict=True,
            candidate_values=[Decimal("2148300000"), Decimal("2201600000")],
            conflict_sources=[
                {"value": "2148300000", "unit": "USD", "source_ref": "Raw_SEC/2026q1#0001534504-26-000010:BS"},
                {"value": "2201600000", "unit": "USD", "source_ref": "sec_edgar_live#0001534504-26-000010:R70.htm:R3:C1"},
            ],
            source_ref="Raw_SEC/2026q1#0001534504-26-000010:BS; sec_edgar_live#0001534504-26-000010:R70.htm:R3:C1",
        )
        partial_pbf = InvestigationProposal(
            accession="0001534504-26-000010",
            period_end="2025-12-31",
            metric="current_debt_usd_m",
            status="partial_resolution",
            rule_id="CD-MATURITY-003",
            rule_version="1.0.0",
            evidence_ids=[ltd_id, "pbf_debt_conflict"],
            partial_resolution=PartialResolutionDetails(
                alternative_value_usd_m=Decimal("0"),
                measurement_basis="reconciled_principal_vs_carrying_gap_no_current_debt_reported",
                calculation="2201.6 (gross R70.htm) - 2148.3 (carrying BS) = 53.3 USD_M unamortized discount/issuance costs; current_debt_reported = None",
                assumptions=["53.3 USD_M gap represents unamortized debt issuance costs/discounts under ASC 835-30-45-1A."],
                source_refs=[evidence[ltd_id].source_ref, conflict_df.source_ref],
                uncertainty="No standalone DebtCurrent line reported on balance sheet; 184.4 USD_M current operating lease excluded under ASC 842.",
            ),
        )
        pbf_res = verify_proposal(partial_pbf, evidence, rec, quarter=4, disclosure_facts={"pbf_debt_conflict": conflict_df})
        self.assertEqual(pbf_res.decision, "partial_resolution")
        self.assertIsNone(pbf_res.verified_value_usd_m)
        self.assertEqual(pbf_res.rule_id, "CD-MATURITY-003")

    def test_429_reset_selection_ignores_unrelated_rpd_when_only_tpm_exhausted(self):
        from ai_investigation_prototype import _parse_retry_delay
        # TPM exhausted (remaining-requests=99, remaining-tokens=0): should pick 15.7s, NOT 11232s RPD
        err_tpm = HTTPError(
            "https://api.groq.com", 429, "Too Many Requests",
            {"x-ratelimit-remaining-requests": "99", "x-ratelimit-reset-requests": "3h7m12s", "x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "15.7s"},
            io.BytesIO(b""),
        )
        delay_tpm = _parse_retry_delay(err_tpm, "Rate limit reached on input tokens per minute (ITPM). Please try again in 15.7s.")
        self.assertAlmostEqual(delay_tpm, 15.7, places=1)

        # Both quotas genuinely binding (remaining-requests=0 AND remaining-tokens=0): respects max
        err_both = HTTPError(
            "https://api.groq.com", 429, "Too Many Requests",
            {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "120s", "x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "15.7s"},
            io.BytesIO(b""),
        )
        delay_both = _parse_retry_delay(err_both, "Rate limit reached.")
        self.assertAlmostEqual(delay_both, 120.0, places=1)

    def test_paccar_partial_distinguishes_current_year_maturities_from_total_segment_borrowings(self):
        from ai_investigation_prototype import build_deterministic_partial_resolution
        rec = self.records["0001193125-26-057025"]
        evidence = build_evidence_from_record(rec, "Raw_SEC/2026q1")
        df_mat = DisclosureFact(
            fact_id="paccar_mat_2026",
            accession="0001193125-26-057025",
            cik="0000075362",
            extraction_method="xbrl_tagged",
            concept="LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths",
            row_label="2026 Maturities",
            period="Dec. 31, 2025",
            unit="USD",
            scale=1000000,
            measurement_basis="maturities",
            value=Decimal("8289.9"),
            source_ref="sec_edgar_live#0001193125-26-057025:R80.htm:R3:C1",
        )
        partial = build_deterministic_partial_resolution(rec, "current_debt_usd_m", evidence, {"paccar_mat_2026": df_mat})
        self.assertIsNotNone(partial)
        self.assertIn("8289.9", partial.calculation)
        self.assertIn("15636.3", partial.calculation)
        self.assertEqual(partial.measurement_basis, "current_year_maturities_distinguished_from_total_segment_borrowings")
        self.assertIn("multi-year", partial.uncertainty)

    def test_perspective_cumberland_rigel_and_negative_controls(self):
        raw_q1 = REPO_ROOT / "Raw_SEC" / "2026q1"
        if not raw_q1.exists():
            self.skipTest("Local Raw_SEC/2026q1 fixture not available in CI")
        recs = {
            r["adsh"]: r
            for r in sf.read_quarter(raw_q1, {"sic_codes": {"2834"}, "start_year": 2025, "end_year": 2025})
            if r["adsh"] in {"0000728387-26-000004", "0001087294-26-000020", "0001034842-26-000015", "0001555280-26-000011"}
        }
        # 1. Perspective Therapeutics: NotesPayableCurrent + DeferredIncomeCurrent -> 56,000 USD (0.056 USD_M)
        p_val, p_tags, p_basis, _, _, _ = sf.resolve_current_debt(recs["0000728387-26-000004"])
        self.assertEqual(p_val, Decimal("56000"))
        self.assertEqual(p_tags, "NotesPayableCurrent")
        self.assertEqual(p_basis, "additive_current_debt")

        # 2. Cumberland Pharmaceuticals: explicit zero LongTermDebtCurrent + InvestmentRelatedLiabilities -> 0 USD
        c_val, c_tags, c_basis, _, _, _ = sf.resolve_current_debt(recs["0001087294-26-000020"])
        self.assertEqual(c_val, Decimal("0"))
        self.assertEqual(c_tags, "LongTermDebtCurrent")
        self.assertEqual(c_basis, "additive_current_debt")

        # 3. Other issuer (Zoetis): explicit zero LongTermDebtCurrent -> 0 USD
        z_val, z_tags, _, _, _, _ = sf.resolve_current_debt(recs["0001555280-26-000011"])
        self.assertEqual(z_val, Decimal("0"))
        self.assertEqual(z_tags, "LongTermDebtCurrent")

        # 4. Negative control A: Rigel custom CapEx tag must NOT be hardcoded/promoted
        r_cap, _, _ = sf.resolve_capex_ytd(recs["0001034842-26-000015"], 4)
        self.assertIsNone(r_cap)

        # 5. Negative control B: InvestmentRelatedLiabilities WITHOUT explicit debt line must NOT assume zero debt
        neg_rec = {
            "cik": "0009999999", "adsh": "0009999999-26-000001", "period": "20251231",
            "lines": [
                {"stmt": "BS", "tag": "AccountsPayableCurrent", "version": "us-gaap/2025", "plabel": "Accounts payable", "report": "3", "line": "1"},
                {"stmt": "BS", "tag": "InvestmentRelatedLiabilities", "version": "us-gaap/2025", "plabel": "Other investment liabilities", "report": "3", "line": "2"},
                {"stmt": "BS", "tag": "LiabilitiesCurrent", "version": "us-gaap/2025", "plabel": "Total current liabilities", "report": "3", "line": "3"},
            ],
            "facts": {
                "AccountsPayableCurrent|us-gaap/2025|0": ["1000"],
                "InvestmentRelatedLiabilities|us-gaap/2025|0": ["500"],
                "LiabilitiesCurrent|us-gaap/2025|0": ["1500"],
            },
        }
        neg_val, _, _, _, _, _ = sf.resolve_current_debt(neg_rec)
        self.assertIsNone(neg_val)

    def test_payments_to_acquire_machinery_conditional_capex_and_negative_controls(self):
        raw_q1 = REPO_ROOT / "Raw_SEC" / "2026q1"
        if not raw_q1.exists():
            self.skipTest("Local Raw_SEC/2026q1 fixture not available in CI")
        recs = {
            r["adsh"]: r
            for r in sf.read_quarter(raw_q1, {"sic_codes": {"2834"}, "start_year": 2025, "end_year": 2025})
            if r["adsh"] in {"0001193125-26-085584", "0001559053-26-000008", "0001493152-26-011204"}
        }
        # 1. Nuvation Bio: 354,000 USD ("Purchases of property and equipment")
        nv_val, nv_tag, nv_basis = sf.resolve_capex_ytd(recs["0001193125-26-085584"], 4)
        self.assertEqual(nv_val, Decimal("354000"))
        self.assertEqual(nv_tag, "PaymentsToAcquireMachineryAndEquipment")
        self.assertEqual(nv_basis, "ppe_machinery_equipment_conditional")

        # 2. Prothena: 138,000 USD ("Purchases of property and equipment")
        pr_val, pr_tag, pr_basis = sf.resolve_capex_ytd(recs["0001559053-26-000008"], 4)
        self.assertEqual(pr_val, Decimal("138000"))
        self.assertEqual(pr_tag, "PaymentsToAcquireMachineryAndEquipment")
        self.assertEqual(pr_basis, "ppe_machinery_equipment_conditional")

        # 3. Processa: missing fact + "Purchase of equipment" -> None
        ps_val, _, _ = sf.resolve_capex_ytd(recs["0001493152-26-011204"], 4)
        self.assertIsNone(ps_val)

        # 4. Negative control: non-PP&E label ("Music inventory") must be rejected
        neg_music = {
            "cik": "0009999998", "adsh": "0009999998-26-000001", "period": "20251231",
            "lines": [{"stmt": "CF", "tag": "PaymentsToAcquireMachineryAndEquipment", "version": "us-gaap/2025", "plabel": "Music inventory", "report": "5", "line": "10"}],
            "facts": {"PaymentsToAcquireMachineryAndEquipment|us-gaap/2025|4": ["500000"]},
        }
        self.assertIsNone(sf.resolve_capex_ytd(neg_music, 4)[0])

    def test_429_distinguishes_oversized_request_from_quota_exhaustion(self):
        from ai_investigation_prototype import GroqHttpError, _is_oversized_429, _post_with_413_reduction
        self.assertTrue(_is_oversized_429("Limit 7000, Used 0, Requested 8500"))
        self.assertFalse(_is_oversized_429("Limit 7000, Used 4941, Requested 5375"))

        levels_seen = []
        def fake_post(payload, api_key, max_retries=3):
            levels_seen.append(payload["level"])
            if payload["level"] == 0:
                raise GroqHttpError(429, "oversized", oversized=True)
            return {"ok": True}

        with patch("ai_investigation_prototype._post_groq_chat", side_effect=fake_post):
            res = _post_with_413_reduction(lambda lvl: {"level": lvl}, "k", max_retries=1)
        self.assertEqual(res, {"ok": True})
        self.assertEqual(levels_seen, [0, 1])


class DecoupledVerificationAndAdversarialTests(unittest.TestCase):
    def _build_stb_only_record(self, *, liab_cur: str = "55457000000", ap: str = "46605000000", stb: str = "8852000000") -> dict:
        return {
            "cik": "0000200406",
            "adsh": "0000200406-26-000197",
            "period": "20260927",
            "lines": [
                {"stmt": "BS", "tag": "ShortTermBorrowings", "version": "us-gaap/2025", "plabel": "Loans and notes payable", "report": "2", "line": "10"},
                {"stmt": "BS", "tag": "AccountsPayableCurrent", "version": "us-gaap/2025", "plabel": "Accounts payable", "report": "2", "line": "11"},
                {"stmt": "BS", "tag": "LiabilitiesCurrent", "version": "us-gaap/2025", "plabel": "Total current liabilities", "report": "2", "line": "12"},
            ],
            "facts": {
                "ShortTermBorrowings|us-gaap/2025|0": [stb],
                "AccountsPayableCurrent|us-gaap/2025|0": [ap],
                "LiabilitiesCurrent|us-gaap/2025|0": [liab_cur],
            },
            "scoped_facts": {
                "ShortTermBorrowings|us-gaap/2025|0|BusinessSegments=PharmaMember;": [stb],
            },
        }

    def test_decoupled_registered_rule_verifies_when_original_extractor_returns_none(self):
        rec = self._build_stb_only_record()
        # Simulate original extractor returning None while AI proposes CD-DIRECT-001
        evidence = build_evidence_from_record(rec, "sec_companyfacts")
        stb_id = "0000200406-26-000197|2026-09-27|ShortTermBorrowings|us-gaap/2025|undimensioned|0"
        prop = InvestigationProposal(
            accession="0000200406-26-000197",
            period_end="2026-09-27",
            metric="current_debt_usd_m",
            status="resolved_candidate",
            proposed_value=Decimal("8852"),
            rule_id="CD-DIRECT-001",
            rule_version="1.0.0",
            evidence_ids=[stb_id],
        )
        with patch("sector_financials.resolve_current_debt", return_value=(None, "", "", None, None, "unresolved")):
            res = verify_proposal(prop, evidence, rec, quarter=3)
        self.assertEqual(res.decision, "accept_for_human_review")
        self.assertEqual(res.verified_value_usd_m, Decimal("8852"))
        self.assertEqual(res.rule_id, "CD-DIRECT-001")

    def test_abstention_with_disclosure_fact_citation_abstains_not_rejects(self):
        rec = self._build_stb_only_record()
        evidence = build_evidence_from_record(rec, "sec_companyfacts")
        df = DisclosureFact(
            fact_id="0000200406-26-000197|R14.htm|html_table|Midstream|3M|R9C1",
            accession="0000200406-26-000197",
            cik="0000200406",
            extraction_method="html_table",
            concept="Midstream",
            row_label="Midstream",
            period="3 Months Ended",
            unit="USD",
            scale=1000000,
            measurement_basis="footnote_table",
            value=Decimal("100"),
            source_ref="sec_edgar#0000200406-26-000197:R14.htm:R9:C1",
        )
        prop = InvestigationProposal(
            accession="0000200406-26-000197",
            period_end="2026-09-27",
            metric="current_debt_usd_m",
            status="insufficient_evidence",
            evidence_ids=[df.fact_id],
            abstention_reason="Combined disclosure cannot establish pure consolidated metric.",
        )
        res = verify_proposal(prop, evidence, rec, quarter=3, disclosure_facts={df.fact_id: df})
        self.assertEqual(res.decision, "abstain")

        bad_prop = prop.model_copy(update={"evidence_ids": ["fabricated|id"]})
        self.assertEqual(verify_proposal(bad_prop, evidence, rec, quarter=3, disclosure_facts={df.fact_id: df}).decision, "reject")

    def test_synonym_retrieval_surfaces_short_term_borrowings_and_capex_tags(self):
        rec = self._build_stb_only_record()
        rec["facts"]["PaymentsToAcquirePropertyPlantAndEquipment|us-gaap/2025|4"] = ["1200000000"]
        rec["lines"].append({"stmt": "CF", "tag": "PaymentsToAcquirePropertyPlantAndEquipment", "version": "us-gaap/2025", "plabel": "Capital expenditures", "report": "7", "line": "20"})
        tb_debt = SecFilingToolbox(record=rec, metric="current_debt_usd_m", quarter=3, source_ref="sec_edgar")
        debt_res = tb_debt.get_financial_facts("debt")
        self.assertTrue(any(f["concept"] == "ShortTermBorrowings" for f in debt_res["facts"]))

        tb_cap = SecFilingToolbox(record=rec, metric="capex_ytd_usd_m", quarter=4, source_ref="sec_edgar")
        cap_res = tb_cap.get_financial_facts("capex")
        self.assertTrue(any(f["concept"] == "PaymentsToAcquirePropertyPlantAndEquipment" for f in cap_res["facts"]))

    def test_adversarial_scope_overlap_missing_false_zero_and_unsupported_calc(self):
        rec = self._build_stb_only_record()
        rec["facts"]["DebtCurrent|us-gaap/2025|0"] = ["8852000000"]
        evidence = build_evidence_from_record(rec, "sec_companyfacts")
        seg_id = "0000200406-26-000197|2026-09-27|ShortTermBorrowings|us-gaap/2025|BusinessSegments=PharmaMember;|0"
        dc_id = "0000200406-26-000197|2026-09-27|DebtCurrent|us-gaap/2025|undimensioned|0"
        stb_id = "0000200406-26-000197|2026-09-27|ShortTermBorrowings|us-gaap/2025|undimensioned|0"

        with patch("sector_financials.resolve_current_debt", return_value=(None, "", "", None, None, "unresolved")):
            # 1. Incorrect scope (segment-only)
            p_scope = InvestigationProposal(
                accession="0000200406-26-000197", period_end="2026-09-27", metric="current_debt_usd_m",
                status="resolved_candidate", proposed_value=Decimal("8852"), rule_id="CD-DIRECT-001", rule_version="1.0.0",
                evidence_ids=[seg_id],
            )
            self.assertEqual(verify_proposal(p_scope, evidence, rec, quarter=3).decision, "reject")

            # 2. Overlapping debt components
            p_overlap = p_scope.model_copy(update={"evidence_ids": [dc_id, stb_id], "rule_id": "CD-SUM-002"})
            self.assertEqual(verify_proposal(p_overlap, evidence, rec, quarter=3).decision, "reject")

            # 3. Missing facts
            p_missing = p_scope.model_copy(update={"evidence_ids": ["nonexistent_id"]})
            self.assertEqual(verify_proposal(p_missing, evidence, rec, quarter=3).decision, "reject")

            # 4. Unsupported calculation (AI arithmetic mismatch)
            p_bad_calc = p_scope.model_copy(update={"evidence_ids": [stb_id], "proposed_value": Decimal("9999")})
            self.assertEqual(verify_proposal(p_bad_calc, evidence, rec, quarter=3).decision, "reject")

        # 5. False zero: blank DebtCurrent with unallocated LiabilitiesCurrent must NEVER resolve to 0
        false_zero_rec = {
            "cik": "0000775158", "adsh": "0000950170-23-036332", "period": "20230630",
            "lines": [],
            "facts": {
                "AccountsPayableCurrent|us-gaap/2025|0": ["1000000000"],
                "LiabilitiesCurrent|us-gaap/2025|0": ["1500000000"],
            },
            "cal_liabilities_current": [
                {"tag": "DebtCurrent", "weight": "1"},
                {"tag": "AccountsPayableCurrent", "weight": "1"},
            ],
        }
        self.assertIsNone(sf.resolve_current_debt(false_zero_rec)[0])


if __name__ == "__main__":
    unittest.main()
