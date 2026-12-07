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
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sector_financials as data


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

    def test_revenue_ties_use_cik(self):
        settings = data.config(2021, 2021, "2834", 1)
        records = [filing(9, 2021, 4, 100), filing(2, 2021, 4, 100)]
        selected, _ = data.select_rankings(records, settings, {"2834": "test"})
        self.assertEqual(selected[0]["cik"], "0000000002")


if __name__ == "__main__":
    unittest.main()
