"""Regression checks for annual membership, fiscal calendars, dimensions and loading gates."""

import copy
import csv
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingest_company
import sector_financials as data


class CompanyRefreshTests(unittest.TestCase):
    def test_refresh_only_ingests_unseen_periodic_accessions(self):
        first_period = ingest_company.date(2025, 1, 1)
        submissions = {"filings": {"recent": {
            "form": ["10-Q", "10-K/A", "10-K", "8-K"],
            "accessionNumber": ["loaded", "amendment", "too-old", "other-form"],
            "filingDate": ["2025-05-01", "2025-05-02", "2025-02-01", "2025-05-03"],
            "reportDate": ["2025-03-31", "2025-01-01", "2024-12-31", "2025-05-03"],
        }}}
        with patch.object(ingest_company, "fetch_submissions", return_value=submissions), \
             patch.object(ingest_company, "ingest_company") as ingest:
            ingest_company.refresh_company("db", "0000000001", "sec", 2025, first_period, ["loaded"], 7)
            ingest.assert_called_once_with(
                "db", "0000000001", "sec", 2025, ingest_company.date.today().year + 1,
                7, submissions, {"amendment"},
            )
            ingest.reset_mock()
            ingest_company.refresh_company(
                "db", "0000000001", "sec", 2025, first_period, ["loaded", "amendment"], 7
            )
            ingest.assert_not_called()

    def test_refresh_defers_until_new_filing_can_be_loaded(self):
        existing = {"accession": "loaded", "filing_form": "10-Q"}
        availability = {"periodic_count": 2, "has_us_gaap": True, "earliest_year": 2025}
        with patch.object(ingest_company, "fetch_all_submissions", return_value={}), \
             patch.object(data, "fetch", return_value=b"{}"), \
             patch.object(ingest_company, "summarize_filing_availability", return_value=availability), \
             patch.object(ingest_company, "build_company_rows", return_value=([existing], [])), \
             patch.object(ingest_company, "load_company") as load:
            ingest_company.ingest_company("db", "0000000001", "sec", 2025, 2026, 7, pending={"new"})
            load.assert_not_called()
            existing["accession"] = "new"
            ingest_company.ingest_company("db", "0000000001", "sec", 2025, 2026, 7, pending={"new"})
            load.assert_called_once_with("db", "0000000001", [existing], [], 7)


class SupplementalIndustrialCashTests(unittest.TestCase):
    def test_scoped_cash_requires_both_exact_members_and_consolidated_total(self):
        tag, version = "CashAndCashEquivalentsAtCarryingValue", "us-gaap/2025"
        key = f"{tag}|{version}|0"
        industrial, captive = data.DEBT_PARTITIONS["37996"][0][0]
        record = {
            "cik": "37996", "lines": [{"tag": tag, "version": version, "stmt": "BS"}],
            "facts": {key: ["100"]}, "scoped_facts": {f"{key}|{industrial}": ["70"], f"{key}|{captive}": ["30"]},
        }
        self.assertEqual(data.scoped_industrial_cash(record, 100), (70, f"{tag}[{industrial}]"))
        record["scoped_facts"][f"{key}|{captive}"] = ["31"]
        self.assertEqual(data.scoped_industrial_cash(record, 100), (None, ""))

    def test_ford_requires_exact_date_reconciliation_and_zero_eliminations(self):
        html = b"""<table><tr><td>September 30, 2025</td></tr>
            <tr><td>Assets</td><td>Company excluding Ford Credit</td><td>Ford Credit</td>
            <td>Eliminations</td><td>Consolidated</td></tr>
            <tr><td>Cash and cash equivalents</td><td>18,024</td><td>8,764</td>
            <td>&mdash;</td><td>26,788</td></tr></table>"""
        record = {"cik": "37996", "period": "20250930", "adsh": "0000037996-25-000186"}
        with patch.object(data, "fetch", return_value=html) as fetch:
            actual, source = data.filing_industrial_cash(record, 26_788_000_000, "SEC contact")
            self.assertEqual(actual, 18_024_000_000)
            self.assertIn("Supplemental balance sheet", source)
            self.assertTrue(fetch.call_args.args[0].endswith("/f-20250930.htm"))
            self.assertEqual(data.filing_industrial_cash(record, 26_789_000_000, "SEC contact"), (None, ""))
        with patch.object(data, "fetch", return_value=html.replace(b"&mdash;", b"1")):
            self.assertEqual(data.filing_industrial_cash(record, 26_788_000_000, "SEC contact"), (None, ""))

    def test_gm_uses_the_matched_date_and_preserves_reported_precision(self):
        html = b"""<table><tr><td>December 31, 2024</td><td>December 31, 2025</td></tr>
            <tr><td>Automotive cash and cash equivalents</td><td>14.5</td><td>15.1</td></tr>
            <tr><td>Total Automotive available liquidity</td><td>35.5</td><td>35.7</td></tr></table>"""
        record = {"cik": "1467858", "period": "20251231", "adsh": "0001467858-26-000013"}
        with patch.object(data, "fetch", return_value=html):
            actual, source = data.filing_industrial_cash(record, 20_945_000_000, "SEC contact")
            self.assertEqual(actual, 15_100_000_000)
            self.assertIn("reported in USD billions", source)
            self.assertEqual(data.filing_industrial_cash(record, 10_000_000_000, "SEC contact"), (None, ""))


def filing(cik, year, quarter, revenue):
    # A non-calendar reporting period is intentional for the second company.
    ends = ("0404", "0704", "1003", "0102") if cik == 2 else ("0331", "0630", "0930", "1231")
    period_year = year + 1 if cik == 2 and quarter == 4 else year
    adsh = f"{cik:010d}-{(year+1)%100:02d}-{quarter:06d}"
    record = dict(
        adsh=adsh,
        cik=str(cik),
        name=f"Fixture company {cik}",
        sic="2834",
        fy=str(year),
        fp="FY" if quarter == 4 else f"Q{quarter}",
        form="10-K" if quarter == 4 else "10-Q",
        period=f"{period_year}{ends[quarter-1]}",
        filed=f"{year+1}0228",
        lines=[],
        facts={},
    )
    for tag, stmt, qtrs, amount, label in [
        ("Revenues", "IS", 4, revenue * 1_000_000, "Total revenues"),
        (data.CASH_TAGS[0], "BS", 0, 10_000_000, "Cash and cash equivalents"),
        ("DebtCurrent", "BS", 0, 5_000_000, "Current debt"),
        (
            data.OCF_TAGS[0],
            "CF",
            quarter,
            quarter * 10_000_000,
            "Net cash from operating activities",
        ),
        (data.CAPEX_TAGS[0], "CF", quarter, quarter * 2_000_000, "Capital expenditures"),
    ]:
        record["lines"].append(
            dict(
                stmt=stmt,
                tag=tag,
                version="us-gaap/2021",
                plabel=label,
                report="1",
                line=str(len(record["lines"]) + 1),
            )
        )
        record["facts"][f"{tag}|us-gaap/2021|{qtrs}"] = [str(amount)]
    return record


def fixture():
    settings = data.config(2021, 2022, "2834", 2)
    records = [
        filing(cik, year, q, revenue)
        for year, amounts in [(2021, [100, 200, 300]), (2022, [400, 200, 300])]
        for cik, revenue in enumerate(amounts, 1)
        for q in range(1, 5)
    ]
    selected, candidates = data.select_rankings(
        records, settings, {"2834": "PHARMACEUTICAL PREPARATIONS"}
    )
    rows, errors = data.quarterly_rows(records, selected)
    assert not errors
    return settings, records, selected, candidates, rows


def bundle(folder, settings, selected, candidates, rows):
    data.write_csv(folder / "sector-financials.csv", rows, data.FIELDS)
    data.write_csv(folder / "annual-rankings.csv", selected)
    data.write_csv(folder / "ranking-candidates.csv", candidates)
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.glob("*.csv")}
    (folder / "manifest.json").write_text(
        json.dumps(
            dict(
                config=settings,
                signature=data.signature(settings),
                files=hashes,
                validation_errors=0,
                rows=len(rows),
                annual_selections=len(selected),
            )
        )
    )


class SectorTests(unittest.TestCase):
    def test_companyfacts_exact_accession_and_mismatch(self):
        _, _, _, _, rows = fixture()
        rows = [r for r in rows if r["cik"] == "0000000001"]
        concepts = {}
        for row in rows:
            for tag, field, instant in [
                (data.CASH_TAGS[0], "cash_usd_m", True),
                (data.OCF_TAGS[0], "ocf_ytd_usd_m", False),
                (data.CAPEX_TAGS[0], "capex_ytd_usd_m", False),
                ("DebtCurrent", "current_debt_usd_m", True),
            ]:
                value = dict(
                    accn=row["accession"], end=row["period_end"], val=int(row[field] * 1_000_000)
                )
                if not instant:
                    value["start"] = "2022-01-01"
                concepts.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(value)
        # A different accession's value must not contaminate this filing's check.
        concepts[data.CASH_TAGS[0]]["units"]["USD"].append(
            dict(accn="different-accession", end=rows[0]["period_end"], val=999)
        )
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            path = cache / "companyfacts-0000000001.json"
            payload = dict(cik=1, facts={"us-gaap": concepts})
            path.write_text(json.dumps(payload))
            self.assertEqual(data.crosscheck_api(rows, "unused", cache), [])
            self.assertTrue(all("cash_usd_m" in r["api_verified_fields"] for r in rows))
            concepts[data.CASH_TAGS[0]]["units"]["USD"][0]["val"] += 1
            path.write_text(json.dumps(payload))
            errors = data.crosscheck_api(rows, "unused", cache)
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0]["field"], "cash_usd_m")

    def test_ambiguous_annual_revenue_blocks_ranking(self):
        record = filing(1, 2021, 4, 100)
        record["facts"]["Revenues|us-gaap/2021|4"].append("200000000")
        with self.assertRaisesRegex(ValueError, "Ambiguous consolidated annual revenue"):
            data.annual_revenue(record)

    def test_partial_or_conflicting_debt_is_not_a_total(self):
        record = filing(1, 2021, 1, 100)
        direct = next(line for line in record["lines"] if line["tag"] == "DebtCurrent")
        component = dict(direct, tag="ShortTermBorrowings", plabel="Short-term borrowings")
        record["lines"].append(component)
        record["facts"]["ShortTermBorrowings|us-gaap/2021|0"] = ["2000000"]
        self.assertEqual(data.current_debt(record)[0], 5_000_000)
        record["facts"]["DebtCurrent|us-gaap/2021|0"].append("6000000")
        self.assertIn("conflicting", data.current_debt(record)[2])
        record["lines"].remove(direct)
        self.assertIsNone(data.current_debt(record)[0])

    def test_capex_concept_change_flags_only_incompatible_differences(self):
        settings, records, selected, candidates, _ = fixture()
        for record in records:
            if record["cik"] == "3" and record["fy"] == "2021" and record["fp"] != "Q1":
                line = next(p for p in record["lines"] if p["tag"] == data.CAPEX_TAGS[0])
                q = 4 if record["fp"] == "FY" else int(record["fp"][1])
                line["tag"] = data.CAPEX_TAGS[1]
                record["facts"][f"{line['tag']}|us-gaap/2021|{q}"] = record["facts"].pop(
                    f"{data.CAPEX_TAGS[0]}|us-gaap/2021|{q}"
                )
        rows, errors = data.quarterly_rows(records, selected)
        self.assertFalse(errors)
        quarters = [r for r in rows if r["cik"] == "0000000003" and r["fiscal_year"] == 2021]
        self.assertEqual([r["capex_quarter_usd_m"] for r in quarters], [2, None, 2, 2])
        self.assertIsNone(quarters[1]["free_cash_flow_usd_m"])
        self.assertIn("concept changed", quarters[1]["review"])
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            bundle(folder, settings, selected, candidates, rows)
            data.load_csv_bundle(folder, settings)
        quarters[0]["cash_usd_m"] = 0
        coverage = data.metric_coverage(quarters)["2834"]
        self.assertEqual(coverage["rows"], 4)
        self.assertEqual(coverage["available"]["cash_usd_m"], 4)
        self.assertEqual(coverage["available"]["free_cash_flow_usd_m"], 3)

    def test_readback_digest_ignores_sql_result_order_but_detects_changes(self):
        rows = fixture()[-1]
        reordered = list(reversed(copy.deepcopy(rows)))
        self.assertEqual(data.row_digest(rows), data.row_digest(reordered))
        reordered[0]["cash_usd_m"] += 1
        self.assertNotEqual(data.row_digest(rows), data.row_digest(reordered))

    def test_ford_partition_requires_both_members_and_reconciliation(self):
        record = filing(37996, 2024, 4, 100)
        version = "us-gaap/2021"
        record["facts"].pop(f"DebtCurrent|{version}|0")
        pair = data.DEBT_PARTITIONS["37996"][0][0]
        parts = {pair[0]: ["1756"], pair[1]: ["53193"]}
        record["debt_components"] = {version: parts}
        for tag, value in (("LiabilitiesCurrent", 106859),
                           ("AccountsPayableAndAccruedLiabilitiesCurrent", 24128),
                           ("OtherLiabilitiesCurrent", 27782)):
            record["lines"].append(dict(stmt="BS", version=version, tag=tag, plabel=tag))
            record["facts"][f"{tag}|{version}|0"] = [str(value)]
        self.assertEqual(data.current_debt(record)[0], 54949)
        parts[pair[1]] = ["53192"]
        self.assertIsNone(data.current_debt(record)[0])
        del parts[pair[1]]
        self.assertIsNone(data.current_debt(record)[0])

    def test_custom_cash_requires_reviewed_issuer_tag_and_label(self):
        record = filing(93410, 2024, 4, 100)
        line = next(p for p in record["lines"] if p["tag"] == data.CASH_TAGS[0])
        record["facts"].pop(f"{line['tag']}|{line['version']}|0")
        line.update(tag="CashAndCashEquivalentsExcludingTimeDeposits", version=record["adsh"])
        record["facts"][f"{line['tag']}|{line['version']}|0"] = ["7725000000"]
        self.assertEqual(data.cash_balance(record)[0], 7725000000)
        line["plabel"] = "Cash, cash equivalents and restricted cash"
        self.assertIsNone(data.cash_balance(record)[0])

    def test_cash_partition_requires_end_of_period_consolidated_crosscheck(self):
        record = filing(75362, 2024, 4, 100)
        version = "us-gaap/2021"
        record["facts"].pop(f"{data.CASH_TAGS[0]}|{version}|0")
        record["scoped_facts"] = {
            f"{data.CASH_TAGS[0]}|{version}|0|BusinessSegments=FinancialServices;": ["181800000"],
            f"{data.CASH_TAGS[0]}|{version}|0|BusinessSegments=TruckPartsAndOther;": ["6122100000"],
        }
        tag = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations"
        record["lines"].append(dict(stmt="CF", tag=tag, version=version,
                                    plabel="Cash and cash equivalents at end of period",
                                    report="2", line="99"))
        record["facts"][f"{tag}|{version}|0"] = ["6303900000"]
        self.assertEqual(data.cash_balance(record)[0], 6303900000)
        record["facts"][f"{tag}|{version}|0"] = ["6303900001"]
        self.assertIsNone(data.cash_balance(record)[0])
        # Candidate evidence remains available for the unresolved quarter.
        row = {"accession": record["adsh"], "cik": "0000075362", "company": record["name"],
               "period_end": "2024-12-31", "fiscal_quarter": 4,
               "filing_url": data.filing_url(record), "review": "cash mapping requires review",
               "cash_usd_m": None, "current_debt_usd_m": 5,
               "ocf_ytd_usd_m": 40, "capex_ytd_usd_m": 8}
        cases = data.recovery_queue([row], [record])
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["next_step"], "verify_component_scope")
        self.assertEqual(sum(bool(c["values"]) for c in cases[0]["candidates"]), 2)

    def test_component_debt_requires_full_balance_sheet_reconciliation(self):
        record = filing(93410, 2024, 4, 100)
        version = "us-gaap/2021"
        record["lines"] = [p for p in record["lines"] if p["tag"] != "DebtCurrent"]
        for tag, value in [
            ("ShortTermBorrowings", 5), ("LiabilitiesCurrent", 15),
            *[(tag, amount) for tag, amount in zip(data.DEBT_BALANCE_CHECKS["93410"], (1, 2, 3, 4))],
        ]:
            record["lines"].append(dict(stmt="BS", version=version, tag=tag, report="1",
                                        line="1", plabel=tag))
            record["facts"][f"{tag}|{version}|0"] = [str(value)]
        self.assertEqual(data.current_debt(record)[0], 5)
        record["facts"][f"LiabilitiesCurrent|{version}|0"] = ["16"]
        self.assertIsNone(data.current_debt(record)[0])

    def test_current_debt_components_allow_custom_other_liability_concepts(self):
        record = filing(1318605, 2024, 4, 100)
        record["lines"] = [line for line in record["lines"] if line["tag"] != "DebtCurrent"]
        values = {
            "LiabilitiesCurrent": 31714,
            "LongTermDebtAndFinanceLeasesCurrent": 1640,
            "AccountsPayableCurrent": 13371,
            "AccruedAndOtherCurrentLiabilities": 13279,
            "ContractWithCustomerLiabilityCurrent": 3424,
        }
        for tag, value in values.items():
            version = record["adsh"] if tag in (
                "LongTermDebtAndFinanceLeasesCurrent", "AccruedAndOtherCurrentLiabilities"
            ) else "us-gaap/2021"
            record["lines"].append(dict(stmt="BS", tag=tag, version=version,
                                        report="1", line="1", plabel=tag))
            record["facts"][f"{tag}|{version}|0"] = [str(value)]
        self.assertEqual(data.current_debt(record)[:2], (1640, "LongTermDebtAndFinanceLeasesCurrent"))
        record["facts"].pop("AccountsPayableCurrent|us-gaap/2021|0")
        self.assertIsNone(data.current_debt(record)[0])

    def test_yearly_selection_rotates(self):
        _, _, selected, _, _ = fixture()
        by_year = {
            year: [r["cik"] for r in selected if r["ranking_year"] == year] for year in (2021, 2022)
        }
        self.assertEqual(by_year[2021], ["0000000003", "0000000002"])
        self.assertEqual(by_year[2022], ["0000000001", "0000000003"])

    def test_noncalendar_quarters_and_roundtrip(self):
        settings, _, selected, candidates, rows = fixture()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            bundle(folder, settings, selected, candidates, rows)
            parsed, _ = data.load_csv_bundle(folder, settings)
            self.assertEqual(len(parsed), 16)
            self.assertEqual(data.row_digest(rows), data.row_digest(parsed))
            self.assertTrue(
                any(r["period_end"] == "2022-01-02" and r["fiscal_year"] == 2021 for r in parsed)
            )
            self.assertTrue(all(r["free_cash_flow_usd_m"] == 8 for r in parsed))

    def test_duplicate_and_arithmetic_fail_even_with_new_checksums(self):
        settings, _, selected, candidates, rows = fixture()
        for defect in ("duplicate", "fcf", "missing", "rank"):
            changed = copy.deepcopy(rows)
            if defect == "duplicate":
                changed.append(copy.deepcopy(changed[0]))
            elif defect == "fcf":
                changed[0]["free_cash_flow_usd_m"] = 999
            elif defect == "missing":
                changed.pop()
            else:
                changed[0]["revenue_rank"] = 2
            with tempfile.TemporaryDirectory() as directory:
                folder = Path(directory)
                bundle(folder, settings, selected, candidates, changed)
                with self.assertRaises(ValueError, msg=defect):
                    data.load_csv_bundle(folder, settings)

    def test_missing_metric_remains_visible(self):
        settings, records, selected, candidates, _ = fixture()
        first = next(
            r for r in records if r["cik"] == "3" and r["fy"] == "2021" and r["fp"] == "Q2"
        )
        first["facts"].pop(f"{data.CAPEX_TAGS[0]}|us-gaap/2021|2")
        rows, errors = data.quarterly_rows(records, selected)
        self.assertFalse(errors)
        flagged = [
            r
            for r in rows
            if r["cik"] == "0000000003"
            and r["ranking_year"] == 2021
            and r["fiscal_quarter"] in (2, 3)
        ]
        self.assertTrue(
            all(r["capex_quarter_usd_m"] is None and r["data_status"] == "review" for r in flagged)
        )
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            bundle(folder, settings, selected, candidates, rows)
            data.load_csv_bundle(folder, settings)

    def test_dimensioned_values_do_not_enter_consolidated_revenue(self):
        record = filing(1, 2021, 4, 100)
        sub = {
            k: record[k]
            for k in ("adsh", "cik", "name", "sic", "fy", "fp", "form", "period", "filed")
        }
        pre = dict(record["lines"][0], adsh=record["adsh"], inpth="0")
        numbers = [
            dict(
                adsh=record["adsh"],
                tag="Revenues",
                version="us-gaap/2021",
                ddate=record["period"],
                qtrs="4",
                uom="USD",
                coreg="",
                segments=segment,
                value=value,
            )
            for segment, value in [
                ("", 100_000_000),
                ("BusinessSegmentsAxis=ExampleMember", 900_000_000),
            ]
        ]

        def encoded(rows):
            stream = io.StringIO()
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)
            return stream.getvalue()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quarter.zip"
            with zipfile.ZipFile(path, "w") as archive:
                for name, rows in [("sub.txt", [sub]), ("pre.txt", [pre]), ("num.txt", numbers)]:
                    archive.writestr(name, encoded(rows))
            parsed = data.read_quarter(path, data.config(2021, 2021, "2834", 5))
            self.assertEqual(data.annual_revenue(parsed[0])[0], 100_000_000)
            self.assertIn(
                "Revenues|us-gaap/2021|4|BusinessSegmentsAxis=ExampleMember",
                parsed[0]["scoped_facts"],
            )

    def test_revenue_ties_use_cik(self):
        settings = data.config(2021, 2021, "2834", 1)
        records = [filing(9, 2021, 4, 100), filing(2, 2021, 4, 100)]
        selected, _ = data.select_rankings(records, settings, {"2834": "test"})
        self.assertEqual(selected[0]["cik"], "0000000002")

    def test_generic_additive_debt_and_zero_debt_reconciliation(self):
        record = filing(99901, 2024, 1, 100)
        version = "us-gaap/2024"
        record["lines"] = [p for p in record["lines"] if p["tag"] != "DebtCurrent"]
        record["facts"].pop("DebtCurrent|us-gaap/2021|0")
        bs_rows = [
            ("AssetsCurrent", 1, 50_000_000),
            ("Assets", 2, 100_000_000),
            ("AccountsPayableCurrent", 3, 10_000_000),
            ("ShortTermBorrowings", 4, 3_000_000),
            ("CommercialPaper", 5, 2_000_000),
            ("LiabilitiesCurrent", 6, 15_000_000),
        ]
        for tag, line_no, amount in bs_rows:
            record["lines"].append(
                dict(stmt="BS", tag=tag, version=version, plabel=tag, report="1", line=str(line_no))
            )
            record["facts"][f"{tag}|{version}|0"] = [str(amount)]
        val, tags, basis, _, _, issue = data.resolve_current_debt(record)
        self.assertEqual(val, 5_000_000)
        self.assertEqual(tags, "CommercialPaper+ShortTermBorrowings")
        self.assertEqual(basis, "additive_current_debt")
        self.assertEqual(issue, "")

        # Zero-debt balance sheet: no debt lines, strict non-debt lines reconcile to LiabilitiesCurrent.
        zero_rec = filing(99902, 2024, 1, 100)
        zero_rec["lines"] = [p for p in zero_rec["lines"] if p["tag"] != "DebtCurrent"]
        zero_rec["facts"].pop("DebtCurrent|us-gaap/2021|0")
        for tag, line_no, amount in [
            ("Assets", 2, 100_000_000),
            ("AccountsPayableCurrent", 3, 10_000_000),
            ("AccruedLiabilitiesCurrent", 4, 5_000_000),
            ("LiabilitiesCurrent", 5, 15_000_000),
        ]:
            zero_rec["lines"].append(
                dict(stmt="BS", tag=tag, version=version, plabel=tag, report="1", line=str(line_no))
            )
            zero_rec["facts"][f"{tag}|{version}|0"] = [str(amount)]
        val, tags, basis, _, _, issue = data.resolve_current_debt(zero_rec)
        self.assertEqual(val, 0)
        self.assertEqual(tags, "none")
        self.assertEqual(basis, "zero_debt_reconciled")
        self.assertEqual(issue, "")

        # Adding an ambiguous "Accrued and other" line must block zero-debt inference.
        zero_rec["lines"].insert(
            -1,
            dict(
                stmt="BS",
                tag="AccruedAndOtherCurrentLiabilities",
                version=version,
                plabel="Accrued and other current liabilities",
                report="1",
                line="4",
            ),
        )
        zero_rec["facts"][f"AccruedAndOtherCurrentLiabilities|{version}|0"] = ["1000000"]
        zero_rec["facts"][f"LiabilitiesCurrent|{version}|0"] = ["16000000"]
        self.assertIsNone(data.resolve_current_debt(zero_rec)[0])

    def test_captive_finance_split_and_metric_basis_persisted(self):
        settings = data.config(2024, 2024, "3711", 2)
        ford_records = [filing(37996, 2024, q, 150) for q in range(1, 5)]
        for rec in ford_records:
            rec["sic"] = "3711"
            version = "us-gaap/2021"
            rec["facts"].pop(f"DebtCurrent|{version}|0")
            pair = data.DEBT_PARTITIONS["37996"][0][0]
            rec["debt_components"] = {version: {pair[0]: ["2000000"], pair[1]: ["8000000"]}}
            for tag, value in (
                ("LiabilitiesCurrent", 20_000_000),
                ("AccountsPayableAndAccruedLiabilitiesCurrent", 6_000_000),
                ("OtherLiabilitiesCurrent", 4_000_000),
            ):
                rec["lines"].append(dict(stmt="BS", version=version, tag=tag, plabel=tag))
                rec["facts"][f"{tag}|{version}|0"] = [str(value)]
        selected, _ = data.select_rankings(ford_records, settings, {"3711": "MOTOR VEHICLES"})
        rows, errors = data.quarterly_rows(ford_records, selected)
        self.assertFalse(errors)
        self.assertTrue(all(r["industrial_current_debt_usd_m"] == 2 for r in rows))
        self.assertTrue(all(r["captive_finance_current_debt_usd_m"] == 8 for r in rows))
        self.assertTrue(all(r["debt_basis"] == "segment_partition_debt" for r in rows))
        self.assertTrue(all(r["cash_basis"] == "cash_and_equivalents" for r in rows))

    def test_companyfacts_verifies_additive_compound_debt(self):
        _, _, _, _, rows = fixture()
        rows = [r for r in rows if r["cik"] == "0000000001"]
        rows[0]["debt_source_tags"] = "ShortTermBorrowings+LongTermDebtCurrent"
        rows[0]["current_debt_usd_m"] = data.Decimal("5")
        concepts = {}
        for row in rows:
            for tag, field, instant in [
                (data.CASH_TAGS[0], "cash_usd_m", True),
                (data.OCF_TAGS[0], "ocf_ytd_usd_m", False),
                (data.CAPEX_TAGS[0], "capex_ytd_usd_m", False),
            ]:
                value = dict(accn=row["accession"], end=row["period_end"], val=int(row[field] * 1_000_000))
                if not instant:
                    value["start"] = "2022-01-01"
                concepts.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(value)
        concepts["ShortTermBorrowings"] = {
            "units": {"USD": [dict(accn=rows[0]["accession"], end=rows[0]["period_end"], val=2_000_000)]}
        }
        concepts["LongTermDebtCurrent"] = {
            "units": {"USD": [dict(accn=rows[0]["accession"], end=rows[0]["period_end"], val=3_000_000)]}
        }
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            path = cache / "companyfacts-0000000001.json"
            path.write_text(json.dumps(dict(cik=1, facts={"us-gaap": concepts})))
            self.assertEqual(data.crosscheck_api(rows, "unused", cache), [])
            self.assertIn("current_debt_usd_m", rows[0]["api_verified_fields"])

    def test_ingest_company_builds_quarterly_rows(self):
        submissions = {
            "cik": "0000320193",
            "name": "APPLE INC",
            "sic": "3571",
            "sicDescription": "ELECTRONIC COMPUTERS",
            "filings": {
                "recent": {
                    "form": ["10-Q", "10-Q"],
                    "accessionNumber": ["0000320193-25-000010", "0000320193-25-000020"],
                    "filingDate": ["2025-01-31", "2025-05-02"],
                    "reportDate": ["2024-12-28", "2025-03-29"],
                }
            },
        }
        companyfacts = {
            "cik": 320193,
            "facts": {
                "us-gaap": {
                    "CashAndCashEquivalentsAtCarryingValue": {
                        "units": {
                            "USD": [
                                {"accn": "0000320193-25-000010", "end": "2024-12-28", "val": 30_000_000_000},
                                {"accn": "0000320193-25-000020", "end": "2025-03-29", "val": 28_000_000_000},
                            ]
                        }
                    },
                    "DebtCurrent": {
                        "units": {
                            "USD": [
                                {"accn": "0000320193-25-000010", "end": "2024-12-28", "val": 10_000_000_000},
                                {"accn": "0000320193-25-000020", "end": "2025-03-29", "val": 12_000_000_000},
                            ]
                        }
                    },
                    "NetCashProvidedByUsedInOperatingActivities": {
                        "units": {
                            "USD": [
                                {"accn": "0000320193-25-000010", "start": "2024-09-29", "end": "2024-12-28", "val": 30_000_000_000, "fy": 2025},
                                {"accn": "0000320193-25-000020", "start": "2024-09-29", "end": "2025-03-29", "val": 54_000_000_000, "fy": 2025},
                            ]
                        }
                    },
                    "PaymentsToAcquirePropertyPlantAndEquipment": {
                        "units": {
                            "USD": [
                                {"accn": "0000320193-25-000010", "start": "2024-09-29", "end": "2024-12-28", "val": 3_000_000_000, "fy": 2025},
                                {"accn": "0000320193-25-000020", "start": "2024-09-29", "end": "2025-03-29", "val": 6_000_000_000, "fy": 2025},
                            ]
                        }
                    },
                }
            },
        }
        rows, audit = ingest_company.build_company_rows(submissions, companyfacts, 2025, 2025)
        self.assertEqual(len(rows), 2)
        self.assertEqual(audit, [])
        self.assertEqual(rows[1]["ocf_quarter_usd_m"], data.Decimal("24000"))
        self.assertEqual(rows[1]["free_cash_flow_usd_m"], data.Decimal("21000"))
        self.assertEqual(rows[0]["debt_basis"], "consolidated_current_debt")

        facts = companyfacts["facts"]["us-gaap"]
        first, second, amendment = "0000320193-25-000010", "0000320193-25-000020", "0000320193-25-000025"
        recent = submissions["filings"]["recent"]
        recent["form"].append("10-Q/A")
        recent["accessionNumber"].append(amendment)
        recent["filingDate"].append("2025-06-01")
        recent["reportDate"].append("2025-03-29")
        for tag, first_value, second_value in [
            ("OperatingIncomeLoss", 8_000_000, 18_000_000),
            ("InterestExpense", 1_000_000, 3_000_000),
            ("DepreciationDepletionAndAmortization", 2_000_000, 5_000_000),
        ]:
            facts[tag] = {"units": {"USD": [
                {"accn": first, "start": "2024-09-29", "end": "2024-12-28", "val": first_value},
                {"accn": second, "start": "2024-09-29", "end": "2025-03-29", "val": second_value},
            ]}}
        facts["CashAndCashEquivalentsAtCarryingValue"]["units"]["USD"].append(
            {"accn": amendment, "end": "2025-03-29", "val": 27_000_000_000}
        )
        rows, _ = ingest_company.build_company_rows(submissions, companyfacts, 2025, 2025)
        self.assertEqual([row["accession"] for row in rows], [first, second, amendment])
        self.assertEqual(rows[1]["ebit_usd_m"], data.Decimal("10"))
        self.assertEqual(rows[1]["interest_expense_usd_m"], data.Decimal("2"))
        self.assertEqual(rows[1]["da_usd_m"], data.Decimal("3"))
        self.assertEqual(rows[2]["filing_form"], "10-Q/A")
        self.assertEqual(rows[2]["cash_usd_m"], data.Decimal("27000"))
        self.assertEqual(rows[2]["available_date"], "2025-06-01")
        self.assertIsNone(rows[2]["ocf_quarter_usd_m"])

    def test_sector_company_history_retains_out_of_rank_years(self):
        selected_filing = filing(1, 2025, 4, 100)
        history_filing = filing(1, 2024, 1, 80)
        other_filing = filing(2, 2024, 1, 100)
        records = [selected_filing, history_filing, other_filing]
        selected = [{"cik": "0000000001", "ranking_year": 2025}]
        targets = data.continuous_history_targets(records, selected, {"2834": "Pharmaceuticals"})
        self.assertEqual([(r["cik"], r["ranking_year"]) for r in targets], [("0000000001", 2024)])
        rows, _ = data.quarterly_rows(records, targets)
        self.assertIsNone(rows[0]["revenue_rank"])
        self.assertEqual(rows[0]["accession"], history_filing["adsh"])

    def test_chevron_alt_cash_tag_and_valero_investing_crosscheck(self):
        # Chevron lowercase 'CashandCashEquivalentsExcludingTimeDepositsatCarryingValue'
        cvx = filing(93410, 2021, 1, 100)
        line = next(p for p in cvx["lines"] if p["tag"] == data.CASH_TAGS[0])
        cvx["facts"].pop(f"{line['tag']}|{line['version']}|0")
        line.update(tag="CashandCashEquivalentsExcludingTimeDepositsatCarryingValue", version=cvx["adsh"])
        cvx["facts"][f"{line['tag']}|{line['version']}|0"] = ["7076000000"]
        self.assertEqual(data.cash_balance(cvx)[0], 7076000000)

        # Valero VIE CapEx partition must reconcile exactly to NetCashProvidedByUsedInInvestingActivities
        vlo = filing(1035002, 2021, 1, 100)
        version = "us-gaap/2021"
        vlo["facts"].pop(f"{data.CAPEX_TAGS[0]}|{version}|1", None)
        for tag in ("NetCashProvidedByUsedInInvestingActivities", "PaymentsForCapitalImprovements",
                    "PaymentsToAcquireInterestInJointVenture", "PaymentsForProceedsFromOtherInvestingActivities"):
            vlo["lines"].append(dict(stmt="CF", tag=tag, version=version, plabel=tag))
        vlo["facts"][f"NetCashProvidedByUsedInInvestingActivities|{version}|1"] = ["-580000000"]
        vlo["facts"][f"PaymentsToAcquireInterestInJointVenture|{version}|1"] = ["12000000"]
        vlo["facts"][f"PaymentsForProceedsFromOtherInvestingActivities|{version}|1"] = ["-2000000"]
        segs = data.CAPEX_OVERRIDES["1035002"]["segments"]
        vlo["scoped_facts"] = {
            f"PaymentsToAcquirePropertyPlantAndEquipment|{version}|1|{segs[0]}": ["160000000"],
            f"PaymentsToAcquirePropertyPlantAndEquipment|{version}|1|{segs[1]}": ["153000000"],
            f"PaymentsToAcquirePropertyPlantAndEquipment|{version}|1|{segs[2]}": ["26000000"],
            f"PaymentsForCapitalImprovements|{version}|1|{segs[0]}": ["230000000"],
            f"PaymentsForCapitalImprovements|{version}|1|{segs[1]}": ["1000000"],
        }
        val, tag, basis = data.resolve_capex_ytd(vlo, 1)
        self.assertEqual(val, 339000000)
        self.assertEqual(basis, "capex_ppe_vie_sum")
        # Mismatch on investing total blocks recovery
        vlo["facts"][f"NetCashProvidedByUsedInInvestingActivities|{version}|1"] = ["-581000000"]
        self.assertIsNone(data.resolve_capex_ytd(vlo, 1)[0])

    def test_paccar_partition_requires_two_reported_current_debt_amounts(self):
        record = filing(75362, 2025, 4, 100)
        version = "us-gaap/2021"
        key = f"DebtCurrent|{version}|0"
        consolidated = data.Decimal(record["facts"][key][0])
        industrial = key + "|BusinessSegments=TruckPartsAndOther;"
        captive = key + "|BusinessSegments=FinancialServices;"
        record["scoped_facts"] = {captive: [str(consolidated)]}
        self.assertEqual(data.resolve_current_debt(record)[3:5], (None, None))
        record["scoped_facts"][industrial] = ["0"]
        self.assertEqual(data.resolve_current_debt(record)[3:5], (data.Decimal(0), consolidated))
        record["scoped_facts"][industrial] = ["1"]
        self.assertEqual(data.resolve_current_debt(record)[3:5], (None, None))

    def test_ford_disposal_group_and_gm_million_rounding(self):
        ford = filing(37996, 2021, 1, 100)
        version = "us-gaap/2021"
        ford["facts"].pop(f"DebtCurrent|{version}|0")
        pair = data.DEBT_PARTITIONS["37996"][0][1]
        ford["debt_components"] = {version: {pair[0]: ["1061000000"], pair[1]: ["48410000000"]}}
        for tag, val in (
            ("LiabilitiesCurrent", 94249000000),
            ("AccountsPayableAndAccruedLiabilitiesCurrent", 23492000000),
            ("OtherLiabilitiesCurrent", 20995000000),
            ("LiabilitiesOfDisposalGroupIncludingDiscontinuedOperationCurrent", 291000000),
        ):
            ford["lines"].append(dict(stmt="BS", version=version, tag=tag, plabel=tag))
            ford["facts"][f"{tag}|{version}|0"] = [str(val)]
        self.assertEqual(data.current_debt(ford)[0], 49471000000)

        # GM allows +/- $1M rounding ONLY when all lines are multiples of $1,000,000
        gm = filing(1467858, 2022, 1, 100)
        gm["facts"].pop(f"DebtCurrent|{version}|0")
        gm_pair = data.DEBT_PARTITIONS["1467858"][0][0]
        gm["debt_components"] = {version: {gm_pair[0]: ["737000000"], gm_pair[1]: ["32300000000"]}}
        for tag, val in (
            ("LiabilitiesCurrent", 79555000000),
            ("AccountsPayableCurrent", 25240000000),
            ("AccruedLiabilitiesCurrent", 21277000000),
        ):
            gm["lines"].append(dict(stmt="BS", version=version, tag=tag, plabel=tag))
            gm["facts"][f"{tag}|{version}|0"] = [str(val)]
        self.assertEqual(data.current_debt(gm)[0], 33037000000)
        # $2M discrepancy is still rejected
        gm["facts"][f"LiabilitiesCurrent|{version}|0"] = ["79556000000"]
        self.assertIsNone(data.current_debt(gm)[0])

    def test_ingest_company_zero_debt_and_comparative_capex(self):
        submissions = {
            "cik": "0001045810",
            "name": "NVIDIA CORP",
            "sic": "3674",
            "sicDescription": "SEMICONDUCTORS & RELATED DEVICES",
            "filings": {
                "recent": {
                    "form": ["10-K"],
                    "accessionNumber": ["0001045810-22-000036"],
                    "filingDate": ["2022-03-18"],
                    "reportDate": ["2022-01-30"],
                }
            },
        }
        companyfacts = {
            "cik": 1045810,
            "facts": {
                "us-gaap": {
                    "CashAndCashEquivalentsAtCarryingValue": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "end": "2022-01-30", "val": 1_990_000_000}]}
                    },
                    "LiabilitiesCurrent": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "end": "2022-01-30", "val": 5_562_000_000}]}
                    },
                    "AccountsPayableCurrent": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "end": "2022-01-30", "val": 1_999_000_000}]}
                    },
                    "AccruedLiabilitiesCurrent": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "end": "2022-01-30", "val": 3_563_000_000}]}
                    },
                    "LongTermDebt": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "end": "2022-01-30", "val": 10_947_000_000}]}
                    },
                    "LongTermDebtNoncurrent": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "end": "2022-01-30", "val": 10_947_000_000}]}
                    },
                    "NetCashProvidedByUsedInOperatingActivities": {
                        "units": {"USD": [{"accn": "0001045810-22-000036", "start": "2021-02-01", "end": "2022-01-30", "val": 9_108_000_000, "fy": 2022}]}
                    },
                    "PaymentsToAcquireProductiveAssets": {
                        "units": {"USD": [{"accn": "0001045810-24-000029", "form": "10-K", "filed": "2024-02-21", "start": "2021-02-01", "end": "2022-01-30", "val": 976_000_000}]}
                    },
                }
            },
        }
        rows, audit = ingest_company.build_company_rows(submissions, companyfacts, 2022, 2022)
        self.assertEqual(len(rows), 1)
        self.assertEqual(audit, [])
        self.assertEqual(rows[0]["current_debt_usd_m"], data.Decimal("0"))
        self.assertEqual(rows[0]["debt_basis"], "zero_debt_reconciled")
        self.assertEqual(rows[0]["capex_ytd_usd_m"], data.Decimal("976"))
        # Comparative CapEx retains the actual disclosing filing accession & date
        self.assertEqual(rows[0]["accession"], "0001045810-22-000036")
        self.assertEqual(rows[0]["capex_source_accession"], "0001045810-24-000029")
        self.assertEqual(rows[0]["capex_source_filing_date"], "2024-02-21")
        self.assertIn("000104581024000029", rows[0]["capex_source_url"])
        self.assertNotIn("capex_ytd_usd_m", rows[0]["api_verified_fields"])

    def test_ingest_company_archives_explicit_period_and_source_precedence(self):
        # 1. Archived submissions are read; 10-Q without fp or YTD duration is NOT guessed from calendar month.
        submissions = {
            "cik": "0000320193",
            "name": "APPLE INC",
            "filings": {
                "recent": {
                    "form": ["10-Q"],
                    "accessionNumber": ["0000320193-25-000001"],
                    "filingDate": ["2025-01-31"],
                    "reportDate": ["2024-12-28"],
                },
                "archived_payloads": [
                    {
                        "form": ["10-Q", "10-Q"],
                        "accessionNumber": ["0000320193-21-000010", "0000320193-21-000099"],
                        "filingDate": ["2021-01-28", "2021-05-01"],
                        "reportDate": ["2020-12-26", "2021-03-27"],
                    }
                ],
            },
        }
        companyfacts = {
            "cik": 320193,
            "facts": {
                "dei": {
                    "DocumentFiscalPeriodFocus": {
                        "units": {"pure": [{"accn": "0000320193-21-000010", "end": "2020-12-26", "val": "Q1"}]}
                    },
                    "DocumentFiscalYearFocus": {
                        "units": {"pure": [{"accn": "0000320193-21-000010", "end": "2020-12-26", "val": 2021}]}
                    },
                },
                "us-gaap": {
                    "CashAndCashEquivalentsAtCarryingValue": {
                        "units": {
                            "USD": [
                                {"accn": "0000320193-21-000010", "end": "2020-12-26", "val": 36_000_000_000},
                                {"accn": "0000320193-21-000099", "end": "2021-03-27", "val": 38_000_000_000},
                            ]
                        }
                    }
                },
            },
        }
        rows, _ = ingest_company.build_company_rows(submissions, companyfacts, 2021, 2025)
        # Only 0000320193-21-000010 (explicit Q1 FY2021 from archived payload) resolves;
        # 2025-01-31 & 2021-05-01 lack explicit fp/duration and are NOT guessed from calendar month.
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["accession"], "0000320193-21-000010")
        self.assertEqual((rows[0]["fiscal_year"], rows[0]["fiscal_quarter"]), (2021, 1))

        # 2. Source precedence SQL guards sector_fsds and non-null metrics against overwrite.
        import load_sector_data
        clauses_sql = " ".join(load_sector_data._company_fact_update_clause_strings(
            ["cik", "fiscal_year", "fiscal_quarter", "source_mode", "industrial_current_debt_usd_m", "cash_usd_m"]
        ))
        self.assertIn("source_mode = 'sector_fsds'", clauses_sql)
        self.assertIn("industrial_current_debt_usd_m", clauses_sql)
        self.assertIn("IS NOT NULL", clauses_sql)

    def test_ingest_company_summarizes_new_issuer_without_periodic_filings(self):
        submissions = {
            "cik": "0002130357",
            "name": "Anthropic, PBC",
            "filings": {
                "recent": {
                    "form": ["4", "424B4", "EFFECT"],
                    "accessionNumber": ["0002130357-26-000003", "0002130357-26-000002", "0002130357-26-000001"],
                    "filingDate": ["2026-12-01", "2026-11-19", "2026-11-18"],
                    "reportDate": ["2026-11-27", "", ""],
                }
            },
        }
        companyfacts = {"cik": 2130357, "facts": {"ffd": {"FeeExhibit": {}}}}
        avail = ingest_company.summarize_filing_availability(submissions, companyfacts)
        self.assertEqual(avail["periodic_count"], 0)
        self.assertFalse(avail["has_us_gaap"])
        self.assertEqual(avail["latest_form"], "4")
        rows, audit = ingest_company.build_company_rows(submissions, companyfacts, 2021, 2026)
        self.assertEqual(rows, [])
        self.assertEqual(audit, [])


if __name__ == "__main__":
    unittest.main()
